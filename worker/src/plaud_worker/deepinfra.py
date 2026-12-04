"""Cloud transcription via DeepInfra's hosted Whisper large-v3.

The same Whisper model the Mac runs locally, run on DeepInfra's GPUs instead, so
the laptop does no transcription work. Chosen with transcription_provider =
"deepinfra" (setup wizard, or TRANSCRIPTION_PROVIDER in worker/.env).

Egress: the recording's audio is uploaded to DeepInfra for each request.
DeepInfra states it keeps request data in memory only, does not store it to
disk, and does not train on it (docs.deepinfra.com/account/data-privacy).

`run()` returns the same shape mlx_whisper.transcribe does ({"text",
"language", "segments": [{"start", "end", "text"}]}), so transcribe.py and
multilang.py treat both engines alike.
"""

from __future__ import annotations

import io
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

API_BASE = "https://api.deepinfra.com/v1/inference/"
DEFAULT_MODEL = "openai/whisper-large-v3"

# Whisper's own decode thresholds, which the pipeline passes to the local model
# (see transcribe._DECODE_OPTS). DeepInfra does not take them as parameters, but
# it returns each segment's scores, so the same rules are applied to its output:
#   * no_speech_prob > 0.6 with avg_logprob < -1.0 is how Whisper decides a
#     window is silence -- such segments are dropped;
#   * compression_ratio > 2.4 marks a repetition loop -- its text is collapsed.
NO_SPEECH_THRESHOLD = 0.6
LOGPROB_THRESHOLD = -1.0
COMPRESSION_RATIO_THRESHOLD = 2.4

# Transient failures (network, 429 busy, 5xx) are retried with these waits.
RETRY_WAITS_S = (5, 20, 60)
SAMPLE_RATE = 16000


class DeepInfraError(RuntimeError):
    """DeepInfra could not transcribe the audio. The recording is marked
    failed and the next run tries it again."""


def _wav_bytes(samples) -> bytes:
    """16 kHz mono float samples in [-1, 1] -> a 16-bit WAV file in memory."""
    import numpy as np

    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _collapse(text: str) -> str:
    from .multilang import _collapse_repeats

    return _collapse_repeats(text)


def to_whisper_result(body: dict) -> dict:
    """DeepInfra's response -> mlx_whisper's result shape, with Whisper's
    silence and repetition rules applied to each segment."""
    segments = []
    for s in body.get("segments") or []:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        if (s.get("no_speech_prob", 0.0) > NO_SPEECH_THRESHOLD
                and s.get("avg_logprob", 0.0) < LOGPROB_THRESHOLD):
            continue
        if s.get("compression_ratio", 0.0) > COMPRESSION_RATIO_THRESHOLD:
            text = _collapse(text)
        segments.append({"start": float(s["start"]), "end": float(s["end"]), "text": text})
    return {
        "text": " ".join(s["text"] for s in segments).strip(),
        "language": body.get("language") or "?",
        "segments": segments,
    }


class DeepInfraWhisper:
    """Whisper large-v3 on DeepInfra. `run()` takes a file path or a 16 kHz
    mono sample array (a clip, as multilang.py cuts them)."""

    name = "deepinfra"
    # Clips (multilang's per-block passes) are many short requests; run this
    # many at once. The local engine runs one at a time on the GPU.
    concurrency = 8

    def __init__(self, api_key: str, *, model: str = DEFAULT_MODEL,
                 client: httpx.Client | None = None, sleep=time.sleep):
        if not api_key:
            raise DeepInfraError("DEEPINFRA_API_KEY is not set")
        self.model = model
        self._key = api_key
        self._client = client or httpx.Client(
            # A long recording uploads and transcribes in one request: allow
            # the read up to 30 min. In testing a 113-min English meeting took
            # ~1.5 min and a 96-min Hindi one ~9 min (Devanagari is token-heavy).
            timeout=httpx.Timeout(connect=30.0, read=1800.0, write=600.0, pool=60.0)
        )
        self._sleep = sleep

    def run(self, audio, language: str | None = None) -> dict:
        if isinstance(audio, (str, Path)):
            path = Path(audio)
            content, filename, mime = path.read_bytes(), path.name, "audio/mpeg"
            if path.suffix.lower() == ".wav":
                mime = "audio/wav"
        else:
            content, filename, mime = _wav_bytes(audio), "clip.wav", "audio/wav"
        return to_whisper_result(self._post(content, filename, mime, language))

    def map(self, clips: list, language: str | None = None) -> list[dict]:
        """run() over many clips, `concurrency` at a time, results in order."""
        if not clips:
            return []
        with ThreadPoolExecutor(max_workers=min(self.concurrency, len(clips))) as pool:
            return list(pool.map(lambda c: self.run(c, language=language), clips))

    def _post(self, content: bytes, filename: str, mime: str, language: str | None) -> dict:
        data = {"task": "transcribe", "temperature": "0"}
        if language:
            data["language"] = language
        url = API_BASE + self.model
        last = ""
        for attempt in range(len(RETRY_WAITS_S) + 1):
            if attempt:
                self._sleep(RETRY_WAITS_S[attempt - 1])
            try:
                resp = self._client.post(
                    url,
                    headers={"Authorization": f"bearer {self._key}"},
                    files={"audio": (filename, content, mime)},
                    data=data,
                )
            except httpx.ReadTimeout:
                # The upload went through and DeepInfra may still be working
                # (and billing); resending now would pay for the same audio
                # again. Leave it to the next scheduled run.
                raise DeepInfraError(
                    "DeepInfra did not answer within the read timeout; "
                    "the next run will try this recording again"
                ) from None
            except httpx.TransportError as e:
                last = f"network error: {type(e).__name__}"
                continue
            if resp.status_code == 200:
                return resp.json()
            last = f"HTTP {resp.status_code}: {resp.text[:200]}"
            if resp.status_code in (401, 403):
                raise DeepInfraError("DeepInfra rejected the API key (check DEEPINFRA_API_KEY)")
            if resp.status_code != 429 and resp.status_code < 500:
                raise DeepInfraError(f"DeepInfra transcription failed: {last}")
        raise DeepInfraError(
            f"DeepInfra unreachable after {len(RETRY_WAITS_S) + 1} tries: {last}"
        )
