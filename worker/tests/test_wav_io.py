"""The worker must read its own WAVs without FFmpeg's shared libraries.

pyannote and torchaudio both decode files through torchcodec, which links
against Homebrew's libav* and only knows FFmpeg 4-8. When Homebrew moved to
FFmpeg 9 (2026-11-25) torchcodec stopped loading: diarization died with
"name 'AudioDecoder' is not defined" and VAD was skipped without a word.
These tests make torchcodec/torchaudio unusable and assert both stages still
get their audio.
"""

import struct
import sys
import types
import wave

import pytest

from plaud_worker import diarize as diarize_mod
from plaud_worker import vad as vad_mod
from plaud_worker.wav_io import load_wav

RATE = 16000
SAMPLES = [0, 16384, -16384, 32767, -32768, 1]


def _write_wav(path, samples=SAMPLES, *, rate=RATE, channels=1, width=2):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        fmt = {1: "B", 2: "<h"}[width]
        w.writeframes(b"".join(struct.pack(fmt, s) for s in samples))
    return str(path)


def test_load_wav_returns_channel_time_float_tensor(tmp_path):
    waveform, rate = load_wav(_write_wav(tmp_path / "a.wav"))
    assert rate == RATE
    assert tuple(waveform.shape) == (1, len(SAMPLES))  # (channel, time)
    assert str(waveform.dtype) == "torch.float32"
    # same scaling torchaudio.load used: int16 / 32768
    assert waveform[0].tolist() == pytest.approx([s / 32768 for s in SAMPLES])


def test_load_wav_keeps_channels_apart(tmp_path):
    # interleaved L R L R: left is all 100s, right all -100s
    path = _write_wav(tmp_path / "s.wav", [100, -100] * 4, channels=2)
    waveform, _ = load_wav(path)
    assert tuple(waveform.shape) == (2, 4)
    assert waveform[0].tolist() == pytest.approx([100 / 32768] * 4)
    assert waveform[1].tolist() == pytest.approx([-100 / 32768] * 4)


def test_load_wav_rejects_non_16_bit(tmp_path):
    path = _write_wav(tmp_path / "b.wav", [0, 128, 255], width=1)
    with pytest.raises(ValueError, match="16-bit"):
        load_wav(path)


class _FakeAnnotation:
    def itertracks(self, yield_label=False):
        seg = types.SimpleNamespace(start=0.0, end=1.5)
        yield seg, None, "SPEAKER_00"

    def labels(self):
        return ["SPEAKER_00"]


def test_diarize_hands_pyannote_a_waveform_not_a_path(tmp_path, monkeypatch):
    """A path makes pyannote decode with torchcodec; a preloaded waveform
    doesn't touch it."""
    seen = []

    class FakePipeline:
        @classmethod
        def from_pretrained(cls, model, token=None):
            return cls()

        def to(self, device):
            return self

        def __call__(self, file, **kw):
            seen.append(file)
            return _FakeAnnotation()

    fake_pyannote = types.ModuleType("pyannote.audio")
    fake_pyannote.Pipeline = FakePipeline
    monkeypatch.setitem(sys.modules, "pyannote.audio", fake_pyannote)
    wav = _write_wav(tmp_path / "rec.pyannote.wav")
    monkeypatch.setattr(diarize_mod, "_to_wav", lambda audio_path: wav)

    result = diarize_mod.diarize("rec.mp3", "hf-token", device_pref="cpu")

    assert [t.speaker for t in result.turns] == ["SPEAKER_00"]
    (file,) = seen
    assert not isinstance(file, str), "pyannote was given a path to decode itself"
    assert tuple(file["waveform"].shape) == (1, len(SAMPLES))
    assert file["sample_rate"] == RATE


def test_vad_reads_the_wav_without_torchaudio(tmp_path, monkeypatch):
    def broken_load(*a, **kw):
        raise RuntimeError("Could not load libtorchcodec")

    fake_torchaudio = types.ModuleType("torchaudio")
    fake_torchaudio.load = broken_load
    monkeypatch.setitem(sys.modules, "torchaudio", fake_torchaudio)

    seen = []
    fake_silero = types.ModuleType("silero_vad")
    fake_silero.load_silero_vad = lambda: "model"

    def get_speech_timestamps(wav, model, sampling_rate, return_seconds):
        seen.append((tuple(wav.shape), sampling_rate))
        return [{"start": 0.0, "end": 0.5}]

    fake_silero.get_speech_timestamps = get_speech_timestamps
    monkeypatch.setitem(sys.modules, "silero_vad", fake_silero)

    # stand in for ffmpeg: write the WAV it would have produced (last argument)
    def fake_run(cmd, **kw):
        _write_wav(cmd[-1])

    monkeypatch.setattr(vad_mod.subprocess, "run", fake_run)

    assert vad_mod.speech_intervals(str(tmp_path / "rec.mp3")) == [(0.0, 0.5)]
    assert seen == [((len(SAMPLES),), RATE)]  # 1-D mono samples at 16 kHz
