"""Riffado -> Plaud switch: the back catalog must not be processed twice.

Plaud names every recording differently from Riffado. The 110 recordings done
before the switch are filed under their Riffado id (ledger rows, caches, Notion
refs), so reconcile has to see them through ``source_ids`` as already done,
while new recordings are keyed by their Plaud id.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from plaud_worker import pipeline, reconcile as reconcile_mod
from plaud_worker.config import Settings
from plaud_worker.ledger import Ledger
from plaud_worker.plaud import PlaudAuthError

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _settings(state_dir: Path) -> Settings:
    return Settings(
        riffado_base_url="http://127.0.0.1:3000",
        riffado_api_key="k",
        notion_token=None,
        notion_parent_page_id="",
        openai_api_key=None,
        hf_token=None,
        riffado_admin_email=None,
        riffado_admin_password=None,
        telegram_bot_token=None,
        telegram_chat_id=None,
        state_dir=state_dir,
    )


def _rec(pid: str, dur_s: int = 600) -> dict:
    return {"id": pid, "title": f"title {pid}", "recorded_at": "2026-10-28T09:41:26Z",
            "duration_ms": dur_s * 1000, "is_trash": False}


class _FakePlaud:
    """Stands in for PlaudClient; records what it was asked for."""

    listing: list[dict] = []
    asked: list[tuple[str, str]] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def list_recordings(self):
        return iter(self.listing)

    def get_recording(self, source_id):
        _FakePlaud.asked.append(("get", source_id))
        return _rec(source_id)

    def download_audio(self, source_id, dest):
        _FakePlaud.asked.append(("download", source_id))
        Path(dest).write_bytes(b"OggS")
        return dest


def test_source_ids_map_both_ways_and_default_to_identity(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    ledger.set_source_id("f_plaud", "RiffadoId")
    assert ledger.key_for("f_plaud") == "RiffadoId"
    assert ledger.source_id_for("RiffadoId") == "f_plaud"
    assert ledger.key_for("f_new") == "f_new"
    assert ledger.source_id_for("f_new") == "f_new"


def test_reconcile_skips_the_mapped_back_catalog_and_keys_new_by_plaud_id(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    ledger = Ledger(tmp_path / "ledger.db")
    ledger.set_source_id("f_old", "RiffOld")
    ledger.upsert("RiffOld", notion_page_id="page-1", status="processed")
    ledger.set_source_id("f_skipme", "RiffSkip")
    ledger.close()
    (tmp_path / "skip_recordings.txt").write_text("RiffSkip\n")

    _FakePlaud.listing = [_rec("f_new"), _rec("f_old"), _rec("f_short", dur_s=6), _rec("f_skipme")]
    monkeypatch.setattr(reconcile_mod, "PlaudClient", _FakePlaud)
    processed = []
    monkeypatch.setattr(reconcile_mod, "process_recording",
                        lambda rid, *a, **k: processed.append(rid))

    report = reconcile_mod.reconcile(s)

    assert processed == ["f_new"]
    assert report.processed == ["f_new"]
    assert report.skipped_done == ["RiffOld"]
    assert sorted(report.skipped_short) == ["RiffSkip", "f_short"]


def test_pipeline_asks_plaud_by_source_id_but_files_audio_by_ledger_key(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    ledger = Ledger(tmp_path / "ledger.db")
    ledger.set_source_id("f_old", "RiffOld")
    _FakePlaud.asked = []
    monkeypatch.setattr(pipeline, "PlaudClient", _FakePlaud)

    class _Stop(Exception):
        pass

    def stop_at_diarize(audio, *a, **k):
        raise _Stop(audio)

    monkeypatch.setattr(pipeline, "diarize_cached", stop_at_diarize)

    with pytest.raises(_Stop) as exc:
        pipeline.process_recording("RiffOld", s, store=None, ledger=ledger)

    assert _FakePlaud.asked == [("get", "f_old"), ("download", "f_old")]
    assert str(exc.value) == str(tmp_path / "audio" / "RiffOld.mp3")


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_lapsed_plaud_login_alerts_with_the_fix_and_fails_the_run(tmp_path, monkeypatch):
    mod = _load_script("sync_and_reconcile")
    s = _settings(tmp_path)
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: s))

    def lapsed(*a, **k):
        raise PlaudAuthError("Plaud list_files failed: Not authenticated")

    monkeypatch.setattr(mod, "_drain_and_reconcile", lapsed)
    alerts = []
    monkeypatch.setattr(mod, "notify_crash", lambda err, **k: alerts.append(err))

    with pytest.raises(SystemExit) as exc:
        mod.main()

    assert exc.value.code == 1
    assert len(alerts) == 1 and "log in to Plaud" in alerts[0]
