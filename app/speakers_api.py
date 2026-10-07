"""/api speaker-key endpoints (credential-free viewer). Imports only viewer-safe
worker modules (naming/voiceprints — no pipeline). Gated on speaker_naming_enabled."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from fastapi.responses import FileResponse

from app.paths import audio_dir, state_dir
from plaud_worker.appconfig import AppConfig
from plaud_worker.meeting_store import load_meeting, save_meeting
from plaud_worker.naming import load_diar, load_or_reconstruct, load_labelmap, write_labelmap
from plaud_worker.voiceprints import VoiceprintStore

_LABEL_RE = re.compile(r"^SPEAKER_\d+$")
_SNIPPET_TARGET_SECONDS = 25.0
_SNIPPET_MAX_SEGMENTS = 8
_NAMING_LOCK = threading.Lock()

router = APIRouter(prefix="/api")


def _vp_store() -> VoiceprintStore:
    return VoiceprintStore(state_dir() / "voiceprints.db")


def _app_config() -> AppConfig:
    """Read state/config.json through AppConfig — the one source of truth.

    This module used to parse that file itself and default `destination` to
    "local" when it was missing, but AppConfig defaults it to "notion". On an
    install with no config.json (the shape here) both defaults applied at once:
    the worker published to Notion while this module believed it was local, so
    the Notion re-publish after a rename was silently skipped and the page kept
    showing the old name. Delegating means the two can never disagree again.

    A corrupt file still degrades to defaults rather than 500-ing the viewer.
    """
    try:
        return AppConfig.load(state_dir())
    except (ValueError, OSError):
        return AppConfig()


def _naming_enabled() -> bool:
    return bool(_app_config().speaker_naming_enabled)


def _destination() -> str:
    return str(_app_config().destination)


def _enqueue_notion(rid: str) -> None:
    q = state_dir() / "relabel_queue"
    q.mkdir(parents=True, exist_ok=True)
    (q / f"{rid}.json").write_text(json.dumps({"recording_id": rid}, ensure_ascii=False))


def _backfill(name: str, state: "Path", *, enqueue_notion: bool) -> dict:
    """Relabel every past meeting where the named voice now clears 0.75.

    Synchronous and test-friendly: does NOT call state_dir() internally —
    takes `state` as a parameter. Threading wrapper in name_speaker calls it
    with state_dir().
    """
    from pathlib import Path as _Path
    state = _Path(state)
    relabeled: list[str] = []
    collisions: list[str] = []

    diar_dir = state / "diar_full"
    if not diar_dir.exists():
        return {"relabeled": relabeled, "collisions": collisions}

    with _NAMING_LOCK:
        store = VoiceprintStore(state / "voiceprints.db")
        try:
            for diar_path in sorted(diar_dir.glob("*.json")):
                rid = diar_path.stem
                # Best-effort per meeting: one bad meeting (corrupt diar, etc.) must
                # not silently abort the whole background sweep (a known failure mode).
                try:
                    diar = load_diar(diar_path)
                    embeddings = diar.embeddings  # {label: [floats]}
                    if not embeddings:
                        continue

                    # The STORED labelmap is the authoritative current-display record
                    # (pipeline writes one per meeting; lazily persisted on first view).
                    stored_lm = load_labelmap(rid, state) or {}
                    lm = dict(stored_lm)  # working copy (may be updated per label)

                    changed = False  # any label needed local relabeling
                    matched = False  # any label cleared 0.75 for name

                    for label, emb in embeddings.items():
                        nm, score = store.match(emb, threshold=0.0)
                        if nm != name or score < 0.75:
                            continue
                        # This label matches 'name' at >= 0.75.
                        matched = True
                        # The persisted labelmap is the authoritative record of the
                        # string currently shown for this label. If it's absent, SKIP
                        # rather than guess the old display (a wrong guess would relabel
                        # the wrong speaker). In production the pipeline writes a labelmap
                        # for every meeting; legacy meetings get one when first viewed.
                        stored_entry = stored_lm.get(label)
                        if stored_entry is None:
                            continue
                        old_display = stored_entry.get("display", label)
                        if old_display == name:
                            continue  # already correct in stored state

                        _apply_relabel(rid, old_display, name)
                        base_entry = dict(stored_entry)
                        base_entry["display"] = name
                        base_entry["name"] = name
                        base_entry["enrolled"] = True
                        lm[label] = base_entry
                        changed = True

                    if changed:
                        write_labelmap(rid, state, lm)
                        relabeled.append(rid)
                    if matched and enqueue_notion:
                        _enqueue_notion(rid)

                    # Collision check: if ≥2 labels in this meeting now map to 'name'
                    all_name_labels = [
                        lbl for lbl, entry in lm.items()
                        if entry.get("name") == name or entry.get("display") == name
                    ]
                    if len(all_name_labels) >= 2:
                        collisions.append(rid)
                        _append_collision_log(rid, name, state)
                except Exception:
                    continue

        finally:
            store.close()

    return {"relabeled": relabeled, "collisions": collisions}


def _append_collision_log(rid: str, name: str, state: "Path") -> None:
    line = json.dumps({"action": "collision", "rid": rid, "name": name})
    with (state / "speaker_log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _require_enabled() -> None:
    if not _naming_enabled():
        raise HTTPException(status_code=404, detail="speaker naming disabled")


@router.get("/speakers")
def list_speakers() -> dict:
    _require_enabled()
    store = _vp_store()
    try:
        return {"speakers": [{"name": n, "samples": c} for n, c in store.names()]}
    finally:
        store.close()


@router.get("/meetings/{rid}/speakers")
def meeting_speakers(rid: str) -> dict:
    _require_enabled()
    store = _vp_store()
    try:
        lm = load_or_reconstruct(rid, store, state_dir(), threshold=0.75)
    finally:
        store.close()
    speakers = [] if lm is None else [
        {"label": k, **{x: v[x] for x in v if x != "label"}}
        for k, v in sorted(lm.items())
    ]
    return {"recording_id": rid, "threshold": 0.75, "speakers": speakers}


def _pick_ranges(turns: list[tuple[float, float]]) -> list[tuple[float, float]]:
    chosen: list[tuple[float, float]] = []
    total = 0.0
    for s, e in sorted(turns, key=lambda r: r[1] - r[0], reverse=True):
        chosen.append((s, e))
        total += e - s
        if total >= _SNIPPET_TARGET_SECONDS or len(chosen) >= _SNIPPET_MAX_SEGMENTS:
            break
    return sorted(chosen)


def _extract(audio: str, ranges: list[tuple[float, float]], out: str) -> None:
    parts, labels = [], []
    for i, (s, e) in enumerate(ranges):
        parts.append(f"[0]atrim={s:.2f}:{e:.2f},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[a{i}]")
    flt = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(ranges)}:v=0:a=1[out]"
    subprocess.run(
        ["ffmpeg", "-y", "-i", audio, "-filter_complex", flt, "-map", "[out]", out],
        check=True, capture_output=True,
    )


@router.get("/audio/{rid}/snippet")
def speaker_snippet(rid: str, label: str) -> FileResponse:
    _require_enabled()
    if not _LABEL_RE.match(label):
        raise HTTPException(status_code=400, detail="bad label")
    base = audio_dir().resolve()
    audio = (base / f"{rid}.mp3").resolve()
    if base != audio.parent or not audio.exists():
        raise HTTPException(status_code=404, detail="audio not found")
    diar_path = state_dir() / "diar_full" / f"{rid}.json"
    if not diar_path.exists():
        raise HTTPException(status_code=404, detail="diarization not found")
    d = json.loads(diar_path.read_text())
    if label not in d.get("embeddings", {}):
        raise HTTPException(status_code=404, detail="label not in meeting")
    turns = [(t["start"], t["end"]) for t in d["turns"] if t["speaker"] == label]
    if not turns:
        raise HTTPException(status_code=404, detail="no audio for label")
    out_dir = state_dir() / "snippets_panel"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{rid}_{label}.mp3"
    if not out.exists():
        if not shutil.which("ffmpeg"):
            raise HTTPException(status_code=500, detail="ffmpeg not found")
        try:
            _extract(str(audio), _pick_ranges(turns), str(out))
        except subprocess.CalledProcessError:
            raise HTTPException(status_code=500, detail="snippet extraction failed")
    return FileResponse(out, media_type="audio/mpeg")


class _NameBody(BaseModel):
    name: str
    scope: str = "all"


class _RenameBody(BaseModel):
    old: str
    new: str


def _append_log(rid: str, label: str, name: str, score: float, *, old_display: str,
                proto_id: "int | None", scope: str, action: str) -> None:
    line = json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "rid": rid,
                       "label": label, "name": name, "score": round(float(score), 4),
                       "old_display": old_display, "proto_id": proto_id,
                       "scope": scope, "action": action})
    with (state_dir() / "speaker_log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _apply_relabel(rid: str, old: str, name: str) -> None:
    """Replace this meeting's display name `old` with `name` in local storage.

    Reads and writes via meeting_store, which covers both notes.db and
    meetings/{rid}.json — on a destination=notion install notes.db is empty and
    only the JSON cache exists, so consulting notes.db alone silently dropped
    every rename. Local-only — the Notion re-publish is queued separately.
    """
    if old == name:
        return
    m = load_meeting(state_dir(), rid)
    if m is None:
        return
    for t in m.transcript:
        if t.speaker == old:
            t.speaker = name
    seen, deduped = set(), []
    for a in m.attendees:
        a.name = name if a.name == old else a.name
        if a.name not in seen:
            seen.add(a.name)
            deduped.append(a)
    m.attendees = deduped

    # The generated summary names the speaker in its prose too ("Guest 1 said
    # ...", "Guest 1: Update sir on findings"). Nothing rewrote that, so a rename
    # left the page contradicting itself: a Sonia transcript under a Guest 1
    # summary, half-renamed in front of the reader.
    #
    # Verbatim transcript text is deliberately NOT rewritten. A synthetic label
    # cannot occur in real speech, and for a real-name rename ("Rajeev" ->
    # "Rajeev Kumar") editing what someone actually said would be corruption.
    # \b keeps "Guest 1" from matching inside "Guest 10".
    sub = re.compile(rf"\b{re.escape(old)}\b").sub
    m.title = sub(name, m.title)
    m.overview = [sub(name, b) for b in m.overview]
    for sec in m.sections:
        sec.heading = sub(name, sec.heading)
        sec.bullets = [sub(name, b) for b in sec.bullets]
    for ai in m.action_items:
        if ai.owner == old:
            ai.owner = name
        ai.task = sub(name, ai.task)
        ai.description = sub(name, ai.description)

    rel = os.path.basename(m.audio_path) if m.audio_path else f"{rid}.mp3"
    save_meeting(state_dir(), m, audio_rel_path=rel)


@router.post("/meetings/{rid}/speakers/{label}/name")
def name_speaker(rid: str, label: str, body: _NameBody) -> dict:
    _require_enabled()
    name = body.name.strip()
    scope = body.scope
    if not name or not _LABEL_RE.match(label):
        raise HTTPException(status_code=400, detail="bad input")
    diar_path = state_dir() / "diar_full" / f"{rid}.json"
    if not diar_path.exists():
        raise HTTPException(status_code=404, detail="diarization not found")
    emb = json.loads(diar_path.read_text()).get("embeddings", {}).get(label)
    if emb is None:
        raise HTTPException(status_code=404, detail="label not in meeting")
    score = 0.0
    proto_id: "int | None" = None
    with _NAMING_LOCK:
        store = _vp_store()
        try:
            # Capture the old display name BEFORE enrolling (so load_or_reconstruct
            # sees the pre-enroll state and returns the current Guest N / display name)
            lm_before = load_or_reconstruct(rid, store, state_dir())
            old_display = lm_before[label]["display"] if (lm_before and label in lm_before) else label
            cur, score = store.match(emb, threshold=0.0)
            already = cur == name and score >= 0.75
            if not already:
                proto_id = store.enroll(name, emb)
        finally:
            store.close()
        _apply_relabel(rid, old_display, name)
        # Update the persisted labelmap with the newly enrolled entry. Reuse the
        # pre-enroll map captured while the store was open (never touch the now-closed
        # store); load_or_reconstruct already persisted it on the call above.
        lm = dict(lm_before) if lm_before else {}
        lm[label] = {
            "label": label,
            "display": name,
            "name": name,
            "score": round(float(score), 4),
            "enrolled": True,
            "total_speech_sec": lm.get(label, {}).get("total_speech_sec", 0.0),
        }
        write_labelmap(rid, state_dir(), lm)
        _append_log(rid, label, name, score, old_display=old_display,
                    proto_id=proto_id, scope=scope, action="skip" if already else "enroll")
        # Queue the Notion re-publish for THIS meeting. Without this the rename
        # only ever landed locally — _backfill enqueues, but it runs solely for
        # scope="all", so renaming a speaker on the meeting in front of you left
        # the published page showing the old name forever.
        if old_display != name and _destination() == "notion":
            _enqueue_notion(rid)
    if scope == "all":
        # Resolve the state dir and destination NOW, not inside the thread. The
        # thread outlives the request, and under pytest it outlives the fixture
        # that points WORKER_STATE_DIR at a tmp dir — a late state_dir() then
        # resolved to the real install and the backfill enqueued "rec1" into the
        # live relabel queue.
        sd, to_notion = state_dir(), _destination() == "notion"
        threading.Thread(
            target=lambda: _backfill(name, sd, enqueue_notion=to_notion),
            daemon=True,
        ).start()
    return {"ok": True, "enrolled": not already, "name": name}


@router.post("/speakers/undo")
def undo_speaker() -> dict:
    _require_enabled()
    log_path = state_dir() / "speaker_log.jsonl"
    if not log_path.exists():
        raise HTTPException(status_code=404, detail="no enrollment log found")

    # Find the last line with action=="enroll"
    entry = None
    for line in reversed(log_path.read_text(encoding="utf-8").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if parsed.get("action") == "enroll":
            entry = parsed
            break

    if entry is None:
        raise HTTPException(status_code=404, detail="no enroll entry to undo")

    rid = entry["rid"]
    label = entry["label"]
    name = entry["name"]
    old_display = entry["old_display"]
    proto_id = entry.get("proto_id")
    score = entry.get("score", 0.0)

    with _NAMING_LOCK:
        store = _vp_store()
        try:
            if proto_id is not None:
                store.delete_prototype(proto_id)
        finally:
            store.close()

        # Revert the current meeting's relabel (swap name → old_display)
        _apply_relabel(rid, name, old_display)

        # Update the labelmap entry back to unenrolled state
        lm = load_labelmap(rid, state_dir()) or {}
        if label in lm:
            base = dict(lm[label])
            base["display"] = old_display
            base["name"] = None
            base["enrolled"] = False
            lm[label] = base
        else:
            lm[label] = {
                "label": label,
                "display": old_display,
                "name": None,
                "score": round(float(score), 4),
                "enrolled": False,
                "total_speech_sec": 0.0,
            }
        write_labelmap(rid, state_dir(), lm)

        _append_log(rid, label, old_display, score, old_display=name,
                    proto_id=proto_id, scope=entry.get("scope", "this"), action="undo")

    return {"ok": True, "reverted": rid}


@router.post("/speakers/rename")
def rename_speaker(body: _RenameBody) -> dict:
    _require_enabled()
    old = body.old.strip()
    new = body.new.strip()
    if not old or not new:
        raise HTTPException(status_code=400, detail="old and new must not be blank")

    with _NAMING_LOCK:
        store = _vp_store()
        try:
            store.rename(old, new)
        finally:
            store.close()

    threading.Thread(
        target=lambda: _backfill(new, state_dir(), enqueue_notion=_destination() == "notion"),
        daemon=True,
    ).start()

    return {"ok": True}
