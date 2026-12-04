"""Make sure the ``ffmpeg`` the worker shells out to actually starts.

Diarization, VAD and Whisper (inside mlx_whisper, which we don't control) all
run ``ffmpeg`` by name, so whatever PATH names is a single point of failure.
On this Mac that is a Homebrew keg linked against ~60 other Homebrew
libraries: upgrade any one of them without it and the binary dies in dyld
before it reads its arguments. That has taken the pipeline down several times
while a second FFmpeg install on the same machine went on working.

``ensure_ffmpeg`` checks before each recording and, when PATH's ffmpeg is
missing or dead, puts the first install that runs in front of it. A bundled
static build (the ``imageio-ffmpeg`` wheel, if it is installed in the venv) is
preferred over every Homebrew one because nothing ``brew`` does can break it.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# Homebrew's FFmpeg formulae, by the paths that stay put across upgrades.
# /opt/homebrew/bin/ffmpeg points at one of them; when it breaks, the other
# usually still runs.
KNOWN_INSTALLS = (
    "/opt/homebrew/opt/ffmpeg/bin/ffmpeg",
    "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
    "/usr/local/opt/ffmpeg/bin/ffmpeg",
)


def starts(binary: str) -> bool:
    """True if this ffmpeg runs at all. A keg with a missing library fails
    here, in the dynamic loader, exactly as it would on a real decode."""
    try:
        return subprocess.run([binary, "-version"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _bundled() -> str | None:
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - not installed, or it found no binary
        return None
    return exe if exe and os.path.isabs(exe) else None


def _put_on_path(binary: str, shim_dir: Path) -> bool:
    """Make ``ffmpeg`` mean `binary` for this process and everything it runs.
    A symlink, because the bundled build is not called ``ffmpeg``. Returns
    True if that is a different binary from the last time."""
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / "ffmpeg"
    changed = not (shim.is_symlink() and os.readlink(shim) == binary)
    if changed:
        tmp = shim_dir / f".ffmpeg.{os.getpid()}"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(binary)
        tmp.replace(shim)  # atomic: another worker process may be mid-decode
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if not parts or parts[0] != str(shim_dir):
        os.environ["PATH"] = os.pathsep.join(
            [str(shim_dir), *(p for p in parts if p != str(shim_dir))])
    return changed


def ensure_ffmpeg(state_dir: Path) -> str | None:
    """Leave ``ffmpeg`` on PATH pointing at a build that starts, and return it.

    Does nothing when PATH's own ffmpeg is the best one available. Returns
    None, changing nothing, when no install on the machine runs -- the decode
    then fails with ffmpeg's own error, as it always did.
    """
    on_path = shutil.which("ffmpeg")
    tried: set[str] = set()
    for binary in (_bundled(), on_path, *KNOWN_INSTALLS):
        if not binary:
            continue
        real = os.path.realpath(binary)
        if real in tried:
            continue
        tried.add(real)
        if not starts(binary):
            continue
        if on_path and real == os.path.realpath(on_path):
            return on_path
        if _put_on_path(binary, Path(state_dir) / "bin"):
            log.warning("ffmpeg: now using %s (PATH had %s)", binary, on_path or "none")
        return binary
    return None
