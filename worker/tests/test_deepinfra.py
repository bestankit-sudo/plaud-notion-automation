import io
import wave

import httpx
import numpy as np
import pytest

from plaud_worker import multilang
from plaud_worker.deepinfra import DeepInfraError, DeepInfraWhisper, to_whisper_result
from plaud_worker.transcribe import LocalWhisper, build_engine, transcribe


def _seg(start, end, text, *, ns=0.0, lp=-0.2, cr=1.2):
    return {"id": 0, "start": start, "end": end, "text": text,
            "no_speech_prob": ns, "avg_logprob": lp, "compression_ratio": cr}


def _engine(handler, sleeps=None):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return DeepInfraWhisper("di-key", client=client,
                            sleep=(sleeps.append if sleeps is not None else lambda s: None))


def _ok(segments, language="hi"):
    return httpx.Response(200, json={"language": language, "segments": segments,
                                     "text": " ".join(s["text"] for s in segments)})


# --- response mapping -------------------------------------------------------

def test_maps_to_whisper_shape():
    r = to_whisper_result({"language": "hi", "segments": [_seg(0, 1.5, " नमस्ते "), _seg(2, 3, " ok")]})
    assert r["language"] == "hi"
    assert r["segments"] == [{"start": 0.0, "end": 1.5, "text": "नमस्ते"},
                             {"start": 2.0, "end": 3.0, "text": "ok"}]
    assert r["text"] == "नमस्ते ok"


def test_drops_segments_whisper_would_call_silence():
    r = to_whisper_result({"segments": [
        _seg(0, 1, "real", ns=0.9, lp=-0.3),      # confident text: kept
        _seg(1, 2, "ghost", ns=0.9, lp=-1.5),     # likely silence + unsure: dropped
        _seg(2, 3, "   "),                        # empty: dropped
    ]})
    assert [s["text"] for s in r["segments"]] == ["real"]


def test_collapses_repetition_loops():
    r = to_whisper_result({"segments": [_seg(0, 5, "他们" * 8, cr=4.0),
                                        _seg(5, 6, "他们他们他们", cr=1.0)]})
    assert r["segments"][0]["text"] == "他们"
    assert r["segments"][1]["text"] == "他们他们他们"  # normal score: left alone


# --- requests ---------------------------------------------------------------

def test_uploads_file_with_auth_and_language(tmp_path):
    audio = tmp_path / "rec.mp3"
    audio.write_bytes(b"ID3fake")
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["body"] = req.content
        return _ok([_seg(0, 1, "hi")])

    r = _engine(handler).run(str(audio), language="hi")
    assert seen["url"] == "https://api.deepinfra.com/v1/inference/openai/whisper-large-v3"
    assert seen["auth"] == "bearer di-key"
    assert b'name="language"' in seen["body"] and b"ID3fake" in seen["body"]
    assert r["segments"][0]["text"] == "hi"


def test_clip_array_is_sent_as_16k_wav():
    seen = {}

    def handler(req):
        body = req.content
        seen["wav"] = body[body.index(b"RIFF"):]
        return _ok([])

    _engine(handler).run(np.zeros(16000, dtype=np.float32))
    with wave.open(io.BytesIO(seen["wav"]), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert w.getnframes() == 16000


def test_retries_busy_and_server_errors_then_succeeds():
    calls, sleeps = [], []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, text="busy")
        if len(calls) == 2:
            return httpx.Response(502, text="bad gateway")
        return _ok([_seg(0, 1, "done")])

    r = _engine(handler, sleeps).run(np.zeros(8000, dtype=np.float32))
    assert r["text"] == "done" and len(calls) == 3 and sleeps == [5, 20]


def test_gives_up_after_retries_on_network_errors():
    def handler(req):
        raise httpx.ConnectError("down")

    with pytest.raises(DeepInfraError, match="unreachable after 4 tries"):
        _engine(handler).run(np.zeros(8000, dtype=np.float32))


def test_read_timeout_is_not_resent():
    calls = []

    def handler(req):
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(DeepInfraError, match="next run"):
        _engine(handler).run(np.zeros(8000, dtype=np.float32))
    assert len(calls) == 1  # resending could pay for the same audio twice


def test_bad_key_fails_fast_without_retrying():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(401, text="unauthorized")

    with pytest.raises(DeepInfraError, match="DEEPINFRA_API_KEY"):
        _engine(handler).run(np.zeros(8000, dtype=np.float32))
    assert len(calls) == 1


def test_missing_key_is_an_error():
    with pytest.raises(DeepInfraError, match="DEEPINFRA_API_KEY"):
        DeepInfraWhisper("")


def test_map_keeps_clip_order():
    def handler(req):
        body = req.content
        with wave.open(io.BytesIO(body[body.index(b"RIFF"):]), "rb") as w:
            n = w.getnframes()
        return _ok([_seg(0, 1, f"n{n}")])

    clips = [np.zeros(n, dtype=np.float32) for n in (800, 1600, 2400, 3200, 4000)]
    out = _engine(handler).map(clips)
    assert [r["text"] for r in out] == ["n800", "n1600", "n2400", "n3200", "n4000"]


# --- engine selection -------------------------------------------------------

class _S:
    def __init__(self, provider, key=None, whisper_model=""):
        self.transcription_provider = provider
        self.deepinfra_api_key = key
        self.whisper_model = whisper_model


def test_build_engine_follows_the_setting():
    assert isinstance(build_engine(_S("deepinfra", "k")), DeepInfraWhisper)
    local = build_engine(_S("local", whisper_model="mlx-community/whisper-large-v3-turbo"))
    assert isinstance(local, LocalWhisper)
    assert local.model == "mlx-community/whisper-large-v3-turbo"


def test_transcribe_uses_the_given_engine(tmp_path):
    class Fake:
        def run(self, audio, language=None):
            return {"language": "en", "segments": [
                {"start": 0.0, "end": 1.0, "text": " hello "},
                {"start": 1.0, "end": 1.0, "text": "zero-length"},
            ]}

    tr = transcribe(str(tmp_path / "x.mp3"), engine=Fake(), use_vad=False)
    assert tr.language == "en"
    assert [s.text for s in tr.segments] == ["hello"]


# --- multilingual path through an engine ------------------------------------

class _ScriptedEngine:
    """Answers each clip by its length in samples: {n_samples: (lang, text)}."""

    def __init__(self, answers, forced=None):
        self.answers, self.forced, self.calls = answers, forced or {}, []

    def map(self, clips, language=None):
        self.calls.append((len(clips), language))
        out = []
        for c in clips:
            lang, text = (self.forced if language else self.answers)[len(c)]
            out.append({"language": language or lang, "text": text})
        return out


def test_transcribe_blocks_redoes_misdetected_blocks_in_the_secondary_language():
    sr = multilang.SAMPLE_RATE
    audio = np.zeros(sr * 10, dtype=np.float32)
    blocks = [
        {"start": 0.0, "end": 2.0, "speaker": "A"},   # 32000 samples: English
        {"start": 2.0, "end": 5.0, "speaker": "B"},   # 48000: misdetected as Korean
        {"start": 5.0, "end": 9.0, "speaker": "B"},   # 64000: Chinese
    ]
    engine = _ScriptedEngine(
        answers={32000: ("en", "Let us start the review now"),
                 48000: ("ko", "noise"),
                 64000: ("zh", "我们今天讨论这个问题")},
        forced={48000: ("zh", "这个价格可以接受")},
    )
    turns = multilang.transcribe_blocks(audio, blocks, secondary="zh", engine=engine)
    assert engine.calls == [(3, None), (1, "zh")]
    assert [(t.speaker, t.text) for t in turns] == [
        ("A", "Let us start the review now"),
        ("B", "这个价格可以接受 我们今天讨论这个问题"),
    ]


def test_detect_flags_a_substantially_chinese_meeting():
    sr = multilang.SAMPLE_RATE
    audio = np.zeros(sr * 20, dtype=np.float32)
    blocks = [{"start": float(i * 2), "end": float(i * 2 + 1 + i * 0.1), "speaker": "A"}
              for i in range(8)]
    answers = {}
    for i, b in enumerate(blocks):
        n = int(b["end"] * sr) - int(b["start"] * sr)
        answers[n] = ("zh", "我们今天讨论这个问题") if i % 2 else ("en", "fine, go ahead with the plan")
    engine = _ScriptedEngine(answers)
    assert multilang.detect(audio, blocks, engine=engine) == (True, "zh")
    assert engine.calls == [(8, None)]
