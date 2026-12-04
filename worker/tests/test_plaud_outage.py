"""A Plaud outage must not look like a crash.

Since the switch to Plaud's MCP server every run-level failure in the log has
been the listing: the server not coming up in time on a stalled Mac ("initialize
timed out after 120s", nine runs) or a network blip on ``list_files`` (six).
None needed a human -- the next run worked -- yet each one killed its run on the
first try and paged "run CRASHED".

So the listing is retried within the run, and a run that still cannot reach
Plaud is counted quietly; it only becomes an alert once the outage has plainly
outlasted a blip.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from plaud_worker import notify, reconcile as reconcile_mod
from plaud_worker.config import Settings
from plaud_worker.notify import clear_crash, notify_unreachable
from plaud_worker.plaud import PlaudAuthError, PlaudError, PlaudUnavailable

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _settings(state_dir: Path) -> Settings:
    return Settings(
        notion_token=None,
        notion_parent_page_id="",
        openai_api_key=None,
        hf_token=None,
        telegram_bot_token=None,
        telegram_chat_id=None,
        state_dir=state_dir,
    )


def _rec(pid: str) -> dict:
    return {"id": pid, "title": f"title {pid}", "recorded_at": "2026-10-28T09:41:26Z",
            "duration_ms": 600_000, "is_trash": False}


def _plaud_failing(monkeypatch, *errors: Exception):
    """A PlaudClient whose listing raises `errors` in turn, then works. Returns
    the list of attempts so tests can count them."""
    pending = list(errors)
    attempts: list[int] = []

    class _Flaky:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def list_recordings(self):
            attempts.append(1)
            if pending:
                raise pending.pop(0)
            return iter([_rec("f_new")])

    monkeypatch.setattr(reconcile_mod, "PlaudClient", _Flaky)
    return attempts


def _reconcile(tmp_path, monkeypatch):
    """Run reconcile with the pipeline stubbed; returns (report, sleeps, events)."""
    monkeypatch.setattr(reconcile_mod, "process_recording", lambda rid, *a, **k: None)
    sleeps: list[float] = []
    events: list[str] = []
    report = reconcile_mod.reconcile(
        _settings(tmp_path), sleep=sleeps.append, on_event=events.append)
    return report, sleeps, events


# ---- within a run: the listing is retried -----------------------------------


def test_a_listing_that_fails_once_is_retried_and_the_run_carries_on(tmp_path, monkeypatch):
    attempts = _plaud_failing(
        monkeypatch, PlaudError("Plaud MCP initialize timed out after 120s"))

    report, sleeps, events = _reconcile(tmp_path, monkeypatch)

    assert report.processed == ["f_new"]
    assert len(attempts) == 2
    assert sleeps == [reconcile_mod.LIST_RETRY_WAITS_S[0]]
    assert any("initialize timed out" in e and "retry" in e for e in events)


def test_the_waits_between_tries_grow(tmp_path, monkeypatch):
    blip = PlaudError("Plaud list_files failed: TypeError: fetch failed")
    attempts = _plaud_failing(monkeypatch, blip, blip)

    report, sleeps, _ = _reconcile(tmp_path, monkeypatch)

    assert report.processed == ["f_new"]
    assert len(attempts) == 3
    assert sleeps == list(reconcile_mod.LIST_RETRY_WAITS_S)
    assert sleeps == sorted(sleeps) and sleeps[0] < sleeps[-1]


def test_plaud_down_for_the_whole_run_is_an_outage_naming_the_last_error(tmp_path, monkeypatch):
    blip = PlaudError("Plaud list_files failed: TypeError: fetch failed")
    attempts = _plaud_failing(monkeypatch, blip, blip, blip, blip)

    with pytest.raises(PlaudUnavailable, match="fetch failed") as exc:
        _reconcile(tmp_path, monkeypatch)

    assert len(attempts) == 1 + len(reconcile_mod.LIST_RETRY_WAITS_S)
    assert isinstance(exc.value, PlaudError)  # still a Plaud failure to old callers


def test_a_lapsed_login_is_not_retried(tmp_path, monkeypatch):
    attempts = _plaud_failing(monkeypatch, PlaudAuthError("Not authenticated"))
    monkeypatch.setattr(reconcile_mod, "process_recording", lambda rid, *a, **k: None)
    sleeps: list[float] = []

    with pytest.raises(PlaudAuthError):
        reconcile_mod.reconcile(_settings(tmp_path), sleep=sleeps.append)

    assert len(attempts) == 1 and sleeps == []


# ---- across runs: an outage alerts late, and once ---------------------------


def _sent(monkeypatch, results=None):
    """Capture Telegram sends; `results` scripts what each send returns."""
    calls: list[str] = []
    script = list(results or [])

    def fake(text, *, token, chat_id, timeout=10.0):
        calls.append(text)
        return script.pop(0) if script else True

    monkeypatch.setattr(notify, "send_telegram", fake)
    return calls


def _unreachable(tmp_path, err="Plaud MCP initialize timed out after 120s"):
    notify_unreachable(err, state_dir=tmp_path, token="t", chat_id="c")


def test_one_unreachable_run_is_not_alerted(tmp_path, monkeypatch):
    calls = _sent(monkeypatch)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT - 1):
        _unreachable(tmp_path)
    assert calls == []


def test_an_outage_that_keeps_going_alerts_once_with_the_error(tmp_path, monkeypatch):
    calls = _sent(monkeypatch)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT + 4):
        _unreachable(tmp_path)

    assert len(calls) == 1
    assert "initialize timed out" in calls[0]
    assert f"{notify.UNREACHABLE_RUNS_BEFORE_ALERT} runs" in calls[0]
    assert "CRASHED" not in calls[0]


def test_a_good_run_in_between_starts_the_count_again(tmp_path, monkeypatch):
    calls = _sent(monkeypatch)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT - 1):
        _unreachable(tmp_path)
    clear_crash(state_dir=tmp_path)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT - 1):
        _unreachable(tmp_path)
    assert calls == []


def test_a_second_outage_after_recovery_alerts_again(tmp_path, monkeypatch):
    calls = _sent(monkeypatch)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT):
        _unreachable(tmp_path)
    clear_crash(state_dir=tmp_path)
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT):
        _unreachable(tmp_path)
    assert len(calls) == 2


def test_an_alert_that_could_not_be_sent_goes_out_on_the_next_run(tmp_path, monkeypatch):
    # No network usually means no Telegram either -- the alert must not be lost.
    calls = _sent(monkeypatch, results=[False, True])
    for _ in range(notify.UNREACHABLE_RUNS_BEFORE_ALERT + 2):
        _unreachable(tmp_path)
    assert len(calls) == 2  # the failed send, then the one that got through


def test_the_outage_count_is_kept_between_runs(tmp_path, monkeypatch):
    _sent(monkeypatch)
    _unreachable(tmp_path)
    state = json.loads((tmp_path / "telegram_alerted.json").read_text())
    assert state[notify._UNREACHABLE_KEY] == 1


# ---- the launchd entry point -------------------------------------------------


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_an_unreachable_plaud_is_counted_not_reported_as_a_crash(tmp_path, monkeypatch, capsys):
    mod = _load_script("sync_and_reconcile")
    s = _settings(tmp_path)
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: s))

    def down(*a, **k):
        raise PlaudUnavailable("Plaud unreachable after 3 tries: fetch failed")

    monkeypatch.setattr(mod, "_drain_and_reconcile", down)
    crashes, outages = [], []
    monkeypatch.setattr(mod, "notify_crash", lambda err, **k: crashes.append(err))
    monkeypatch.setattr(mod, "notify_unreachable", lambda err, **k: outages.append(err))

    with pytest.raises(SystemExit) as exc:
        mod.main()

    assert exc.value.code == 1
    assert crashes == []
    assert outages == ["Plaud unreachable after 3 tries: fetch failed"]
    out = capsys.readouterr().out
    assert "next run" in out and "run crashed" not in out
