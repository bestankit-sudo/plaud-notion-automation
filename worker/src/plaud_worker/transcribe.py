"""Transcription: Whisper large-v3, run locally (MLX, Apple GPU) or on DeepInfra.

Produces time-stamped segments that the diarization stage aligns speakers to.
Which engine runs is the transcription_provider setting (see build_engine):
"local" keeps the audio on the Mac; "deepinfra" uploads it (deepinfra.py).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

# Full large-v3 — best accuracy (especially non-English); ~3GB on first download.
DEFAULT_MODEL = "mlx-community/whisper-large-v3-mlx"

# Anti-hallucination: stop repetition cascades on noisy audio and don't let a
# bad chunk poison later ones. deepinfra.py applies the same thresholds to the
# scores DeepInfra returns.
_DECODE_OPTS = dict(
    condition_on_previous_text=False,
    compression_ratio_threshold=2.4,
    no_speech_threshold=0.6,
)


class LocalWhisper:
    """MLX Whisper on the Apple GPU. `run()` takes a file path or a 16 kHz
    mono sample array and returns mlx_whisper's result dict."""

    name = "local"
    concurrency = 1  # one decode at a time on the GPU

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model

    def run(self, audio, language: str | None = None) -> dict:
        import mlx_whisper

        return mlx_whisper.transcribe(
            audio, path_or_hf_repo=self.model,
            language=language,  # None = auto-detect
            **_DECODE_OPTS,
        )

    def map(self, clips: list, language: str | None = None) -> list[dict]:
        return [self.run(c, language=language) for c in clips]


def build_engine(settings):
    """The Whisper engine settings.transcription_provider names."""
    if getattr(settings, "transcription_provider", "local") == "deepinfra":
        from .deepinfra import DeepInfraWhisper

        return DeepInfraWhisper(settings.deepinfra_api_key)
    return LocalWhisper(getattr(settings, "whisper_model", "") or DEFAULT_MODEL)


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    language: str
    text: str
    segments: list[Segment]


def transcribe(
    audio_path: str,
    *,
    model: str = DEFAULT_MODEL,
    language: str | None = None,
    use_vad: bool = True,
    engine=None,
) -> Transcript:
    """`engine` is a LocalWhisper or DeepInfraWhisper (build_engine); without
    one, `model` runs locally."""
    engine = engine or LocalWhisper(model)
    result = engine.run(audio_path, language=language)  # language None = auto-detect
    segments = [
        Segment(start=float(s["start"]), end=float(s["end"]), text=s["text"].strip())
        for s in result.get("segments", [])
        # drop empty / zero-duration artifacts Whisper sometimes emits
        if s["text"].strip() and float(s["end"]) > float(s["start"])
    ]
    if use_vad:
        from .vad import clean_segments, speech_intervals

        try:
            intervals = speech_intervals(audio_path)
        except Exception:
            intervals = None  # VAD is best-effort; never block transcription
        segments = clean_segments(segments, intervals)
    return Transcript(
        language=result.get("language", "?"),
        text=" ".join(s.text for s in segments).strip(),
        segments=segments,
    )


def transcribe_cached(audio_path: str, *, cache_path: Path, **kwargs) -> Transcript:
    """transcribe() with an on-disk cache. Whisper is the slow (or paid) stage,
    and the transcript never changes for a given recording — so cache it once
    and let speaker re-identification / re-rendering reuse it for free."""
    if cache_path.exists():
        d = json.loads(cache_path.read_text())
        return Transcript(
            language=d["language"],
            text=d["text"],
            segments=[Segment(**s) for s in d["segments"]],
        )
    tr = transcribe(audio_path, **kwargs)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {"language": tr.language, "text": tr.text,
             "segments": [asdict(s) for s in tr.segments]},
            ensure_ascii=False,
        )
    )
    return tr
