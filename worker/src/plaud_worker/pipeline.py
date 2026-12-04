"""Orchestrator: one recording -> a Circleback-style Notion page.

    pull metadata -> download audio -> transcribe -> diarize -> identify speakers
    -> summarize -> write to destination -> record in ledger
"""

from __future__ import annotations

from datetime import datetime, timezone

from .config import Settings
from .destinations import build_destination
from .diarize import diarize_cached, label_segments
from .ffmpeg_bin import ensure_ffmpeg
from .identify import identify_speakers
from .ledger import Ledger
from .models import Attendee, Meeting
from .naming import attendee_names, display_names
from .plaud import PlaudClient
from .summarizers import build_summarizer
from .transcribe import transcribe_cached
from .voiceprints import VoiceprintStore


def _labelled_transcript(audio_path: str, rid: str, diar, settings) -> list:
    """Speaker-labelled transcript turns. Multilingual meetings (mixed
    Chinese/Hindi/English) are transcribed per speaker-block so each turn keeps
    its original language; monolingual meetings use the faster single pass.
    Both the multilingual flag and the per-block result are cached."""
    import json as _json

    from .models import TranscriptTurn
    from . import multilang
    from .transcribe import build_engine
    from .wav_io import decode_16k

    # Local MLX Whisper or DeepInfra, per settings.transcription_provider.
    engine = build_engine(settings)

    ml_dir = settings.state_dir / "transcripts_ml"
    ml_cache = ml_dir / f"{rid}.json"
    if ml_cache.exists():
        data = _json.loads(ml_cache.read_text())
        return [TranscriptTurn(speaker=t["speaker"], text=t["text"]) for t in data]

    # The language plan: per-block or single pass, and the single pass's
    # language (voted on by clips across the meeting, not just its opening).
    flag_path = settings.state_dir / "ml_flag" / f"{rid}.json"
    tr_cache = settings.state_dir / "transcripts" / f"{rid}.json"
    blocks = multilang.merge_blocks(diar.turns)
    flag = _json.loads(flag_path.read_text()) if flag_path.exists() else None
    if flag is not None and not flag["multilingual"] and "language" not in flag \
            and not tr_cache.exists():
        flag = None  # written before the language vote, and still untranscribed
    if flag is None:
        audio = decode_16k(audio_path)
        plan = multilang.plan_languages(audio, blocks, engine=engine)
        flag = {"multilingual": plan.per_block, "secondary": plan.secondary,
                "language": plan.language, "opening": plan.opening, "votes": plan.votes}
        flag_path.parent.mkdir(parents=True, exist_ok=True)
        flag_path.write_text(_json.dumps(flag))
    is_ml, secondary = flag["multilingual"], flag.get("secondary")

    if not is_ml:
        tr = transcribe_cached(
            audio_path,
            cache_path=tr_cache,
            engine=engine,
            language=flag.get("language"),
        )
        return label_segments(tr.segments, diar.turns)

    audio = decode_16k(audio_path)
    turns = multilang.transcribe_blocks(audio, blocks, secondary=secondary, engine=engine)
    ml_dir.mkdir(parents=True, exist_ok=True)
    ml_cache.write_text(_json.dumps([{"speaker": t.speaker, "text": t.text} for t in turns],
                                    ensure_ascii=False))
    return turns


def _write_meeting(meeting: Meeting, settings: Settings, ledger: Ledger,
                   *, parent_page_id: str | None = None) -> str:
    """Publish the meeting to the configured destination, record the ref, and
    return it. Notion publishes update in place when the prior page still exists."""
    destination = build_destination(settings, parent_page_id=parent_page_id)
    try:
        prior = ledger.get_ref(meeting.recording_id, destination.name)
        ref = destination.publish(meeting, prior_ref=prior)
    finally:
        close = getattr(destination, "close", None)
        if close:
            close()
    ledger.set_ref(meeting.recording_id, destination.name, ref)
    ledger.upsert(
        meeting.recording_id,
        notion_page_id=(ref if destination.name == "notion" else None),
        status="processed",
    )
    if destination.name == "notion":
        # link back to the page for the caller to open
        meeting.source_url = "https://www.notion.so/" + ref.replace("-", "")
    return ref


def process_recording(
    rid: str,
    settings: Settings,
    *,
    store: VoiceprintStore,
    ledger: Ledger,
    parent_page_id: str | None = None,
    write: bool = True,
    recording: dict | None = None,
) -> Meeting:
    """`recording` stands in for Plaud's metadata (title, recorded_at,
    duration_ms). scripts/process_combined.py passes it, with the joined audio
    already at state/audio/<rid>.mp3, when one meeting was split across
    several Plaud recordings."""
    # `rid` is the ledger key; for the Riffado-era back catalog Plaud knows the
    # recording by a different id (see Ledger.source_ids).
    source_id = ledger.source_id_for(rid)
    audio_dir = settings.state_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    dest = audio_dir / f"{rid}.mp3"
    if recording is not None and dest.exists():
        rec = recording
    else:
        with PlaudClient() as r:
            rec = recording or r.get_recording(source_id)
            if not dest.exists():
                r.download_audio(source_id, str(dest))

    # Everything from here decodes by shelling out to `ffmpeg`; make sure the
    # one PATH names still starts (a brew upgrade can break it between runs).
    ensure_ffmpeg(settings.state_dir)
    diar = diarize_cached(
        str(dest), settings.hf_token, cache_path=settings.state_dir / "diar_full" / f"{rid}.json"
    )
    # Precision-first: a borderline voice stays a 'Guest' rather than risk a
    # wrong name (we prefer more speakers over a mis-attribution). 0.75 is
    # calibrated from leave-one-out over the prototype library: it cuts the
    # impostor false-accept rate hard (0.55 let voices match a wrong name at
    # ~0.57) while genuine speakers still clear it via their closest prototype.
    id_map = identify_speakers(diar, store, threshold=0.75)
    labelled = _labelled_transcript(str(dest), rid, diar, settings)

    display = display_names(labelled, id_map)
    from .naming import build_labelmap, write_labelmap
    write_labelmap(rid, settings.state_dir, build_labelmap(diar, id_map, display, store))
    for turn in labelled:
        turn.speaker = display.get(turn.speaker, turn.speaker)
    transcript_text = "\n".join(f"{t.speaker}: {t.text}" for t in labelled)

    participants = attendee_names(display)
    gen_title, overview, sections, actions = build_summarizer(settings).summarize(
        transcript_text,
        title=rec.get("title") or "Untitled",
        participants=participants,
    )

    recorded_at = datetime.fromisoformat(rec["recorded_at"].replace("Z", "+00:00"))
    meeting = Meeting(
        recording_id=rid,
        title=gen_title or rec.get("title") or "Untitled recording",
        recorded_at=recorded_at.astimezone(timezone.utc),
        duration_ms=rec.get("duration_ms"),
        audio_path=str(dest),
        overview=overview,
        sections=sections,
        action_items=actions,
        attendees=[Attendee(name=p) for p in participants],
        transcript=labelled,
    )

    # cache the structured meeting so a later speaker-rename can re-render the
    # page without re-transcribing (see scripts/rename_speaker.py)
    import json as _json

    meetings_dir = settings.state_dir / "meetings"
    meetings_dir.mkdir(parents=True, exist_ok=True)
    (meetings_dir / f"{rid}.json").write_text(_json.dumps(meeting.to_dict(), ensure_ascii=False))

    if write:
        _write_meeting(meeting, settings, ledger, parent_page_id=parent_page_id)
    return meeting
