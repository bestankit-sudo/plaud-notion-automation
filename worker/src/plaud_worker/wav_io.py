"""Read the worker's own WAV files without FFmpeg's shared libraries.

Diarization and VAD both start by having the ``ffmpeg`` CLI write a 16 kHz mono
16-bit WAV. Reading that file back used to go through torchcodec (directly for
``torchaudio.load``, inside pyannote for a path), which links against
Homebrew's libav* at import time and only knows FFmpeg 4-8. Every Homebrew
FFmpeg major bump therefore broke the pipeline -- FFmpeg 9 did on 2026-11-25.

A PCM WAV needs no codec, so the standard library reads it. The ``ffmpeg``
binary is still required, but any version of it will do.
"""

from __future__ import annotations

import wave
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import torch


def load_wav(path: str | Path) -> "tuple[torch.Tensor, int]":
    """Return ``(waveform, sample_rate)`` for a 16-bit PCM WAV: a float32
    ``(channel, time)`` tensor in [-1, 1) -- the shape and scaling
    ``torchaudio.load`` gave, and what pyannote takes as preloaded audio."""
    import numpy as np
    import torch

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(
                f"{path}: expected 16-bit PCM (what ffmpeg writes for .wav), "
                f"got {8 * w.getsampwidth()}-bit"
            )
        channels, rate = w.getnchannels(), w.getframerate()
        pcm = w.readframes(w.getnframes())
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    return torch.from_numpy(samples).reshape(-1, channels).T.contiguous(), rate
