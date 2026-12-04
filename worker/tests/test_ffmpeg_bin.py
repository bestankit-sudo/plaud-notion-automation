"""The worker must not die with the one ffmpeg that PATH happens to name.

Every decode -- diarization, VAD, Whisper -- shells out to ``ffmpeg`` by name.
That name is a Homebrew keg, and a ``brew upgrade`` of one of its ~60 libraries
leaves it unable to start (it has, repeatedly: 54 recordings failed that way
between 2026-10-28 and 2026-11-25) while another install on the same Mac still
runs fine. So before decoding, the worker checks that ``ffmpeg`` starts and,
if not, puts one that does in front of it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from plaud_worker import ffmpeg_bin, pipeline
from plaud_worker.config import Settings
from plaud_worker.ledger import Ledger


def _ffmpeg(path: Path, *, works: bool = True) -> Path:
    """A stand-in ffmpeg: starts and reports a version, or fails like a keg
    whose libraries went missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho 'ffmpeg version fake ({path})'\n" if works
                    else "#!/bin/sh\necho 'dyld: Library not loaded' >&2\nexit 134\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A Mac with nothing installed: an empty PATH dir and no known installs.
    Tests add ffmpegs to it. Restores PATH afterwards."""
    path_dir = tmp_path / "pathbin"
    path_dir.mkdir()
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", ())
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # not installed
    return types.SimpleNamespace(path_dir=path_dir, state=tmp_path / "state", root=tmp_path)


def _what_ffmpeg_runs() -> str:
    """What a caller that just says `ffmpeg` gets."""
    return subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True).stdout


def test_a_working_ffmpeg_on_path_is_left_alone(machine):
    mine = _ffmpeg(machine.path_dir / "ffmpeg")
    path_before = os.environ["PATH"]

    assert ffmpeg_bin.ensure_ffmpeg(machine.state) == str(mine)

    assert os.environ["PATH"] == path_before
    assert not machine.state.exists()


def test_a_broken_ffmpeg_on_path_gives_way_to_an_install_that_runs(machine, monkeypatch):
    _ffmpeg(machine.path_dir / "ffmpeg", works=False)
    other = _ffmpeg(machine.root / "keg" / "bin" / "ffmpeg")
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", (str(other),))

    assert ffmpeg_bin.ensure_ffmpeg(machine.state) is not None

    assert str(other) in _what_ffmpeg_runs()


def test_no_ffmpeg_on_path_at_all_finds_a_known_install(machine, monkeypatch):
    # launchd's PATH once lacked Homebrew entirely
    other = _ffmpeg(machine.root / "keg" / "bin" / "ffmpeg")
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", (str(other),))

    ffmpeg_bin.ensure_ffmpeg(machine.state)

    assert str(other) in _what_ffmpeg_runs()


def test_the_first_known_install_that_runs_is_the_one_used(machine, monkeypatch):
    dead = _ffmpeg(machine.root / "keg-a" / "bin" / "ffmpeg", works=False)
    alive = _ffmpeg(machine.root / "keg-b" / "bin" / "ffmpeg")
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", (str(dead), str(alive)))

    ffmpeg_bin.ensure_ffmpeg(machine.state)

    assert str(alive) in _what_ffmpeg_runs()


def test_when_nothing_runs_nothing_is_changed(machine, monkeypatch):
    _ffmpeg(machine.path_dir / "ffmpeg", works=False)
    dead = _ffmpeg(machine.root / "keg" / "bin" / "ffmpeg", works=False)
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", (str(dead),))
    path_before = os.environ["PATH"]

    assert ffmpeg_bin.ensure_ffmpeg(machine.state) is None

    assert os.environ["PATH"] == path_before


def test_a_replacement_that_breaks_later_is_replaced_in_turn(machine, monkeypatch):
    _ffmpeg(machine.path_dir / "ffmpeg", works=False)
    first = _ffmpeg(machine.root / "keg-a" / "bin" / "ffmpeg")
    second = _ffmpeg(machine.root / "keg-b" / "bin" / "ffmpeg")
    monkeypatch.setattr(ffmpeg_bin, "KNOWN_INSTALLS", (str(first), str(second)))
    ffmpeg_bin.ensure_ffmpeg(machine.state)
    assert str(first) in _what_ffmpeg_runs()

    _ffmpeg(first, works=False)  # a brew upgrade mid-run
    ffmpeg_bin.ensure_ffmpeg(machine.state)

    assert str(second) in _what_ffmpeg_runs()
    assert os.environ["PATH"].split(os.pathsep).count(str(machine.state / "bin")) == 1


def test_a_bundled_ffmpeg_is_preferred_to_any_homebrew_one(machine, monkeypatch):
    # The imageio-ffmpeg wheel ships a static build that links nothing from
    # Homebrew. It is not named `ffmpeg`, so it has to be put on PATH as one.
    _ffmpeg(machine.path_dir / "ffmpeg")
    bundled = _ffmpeg(machine.root / "site-packages" / "ffmpeg-macos-aarch64-v7.1")
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg",
                        types.SimpleNamespace(get_ffmpeg_exe=lambda: str(bundled)))

    ffmpeg_bin.ensure_ffmpeg(machine.state)

    assert str(bundled) in _what_ffmpeg_runs()


def test_a_bundled_ffmpeg_that_cannot_be_found_is_no_obstacle(machine, monkeypatch):
    mine = _ffmpeg(machine.path_dir / "ffmpeg")

    def missing():
        raise RuntimeError("No ffmpeg exe could be found.")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg",
                        types.SimpleNamespace(get_ffmpeg_exe=missing))

    assert ffmpeg_bin.ensure_ffmpeg(machine.state) == str(mine)


def test_each_recording_checks_ffmpeg_before_it_decodes(tmp_path, monkeypatch):
    order: list[str] = []

    class _Plaud:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_recording(self, source_id):
            return {"id": source_id, "title": "t", "recorded_at": "2026-10-28T09:41:26Z",
                    "duration_ms": 600_000, "is_trash": False}

        def download_audio(self, source_id, dest):
            Path(dest).write_bytes(b"OggS")
            return dest

    class _Stop(Exception):
        pass

    def decode(*a, **k):
        order.append("decode")
        raise _Stop

    monkeypatch.setattr(pipeline, "PlaudClient", _Plaud)
    monkeypatch.setattr(pipeline, "ensure_ffmpeg", lambda state_dir: order.append(f"ffmpeg:{state_dir}"))
    monkeypatch.setattr(pipeline, "diarize_cached", decode)
    s = Settings(notion_token=None, notion_parent_page_id="", openai_api_key=None, hf_token=None,
                 telegram_bot_token=None, telegram_chat_id=None, state_dir=tmp_path)

    with pytest.raises(_Stop):
        pipeline.process_recording("f_1", s, store=None, ledger=Ledger(tmp_path / "ledger.db"))

    assert order == [f"ffmpeg:{tmp_path}", "decode"]
