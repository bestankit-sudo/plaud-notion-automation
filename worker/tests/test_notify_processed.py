"""The opt-in "processed" note: one line per new recording, title + page link.

The failure alerts carry no meeting content, so this one stays off until
``PLAUD_NOTIFY_PROCESSED`` turns it on. When it is on, a recording that was just
processed says so once, with the title the summary gave it and the link to its
page.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from plaud_worker import notify, reconcile as reconcile_mod
from plaud_worker.config import Settings
from plaud_worker.reconcile import ReconcileReport


def _sent(monkeypatch):
    calls: list[str] = []

    def fake(text, *, token, chat_id, timeout=10.0):
        calls.append(text)
        return True

    monkeypatch.setattr(notify, "send_telegram", fake)
    return calls


def _report(*meetings: tuple[str, str | None]) -> ReconcileReport:
    return ReconcileReport(
        processed=[f"f_{i}" for i in range(len(meetings))],
        processed_meetings=list(meetings),
    )


def test_it_is_off_unless_turned_on(monkeypatch):
    monkeypatch.delenv("PLAUD_NOTIFY_PROCESSED", raising=False)
    calls = _sent(monkeypatch)

    notify.notify_processed(
        _report(("Weekly sync", "https://www.notion.so/abc")), token="t", chat_id="c")

    assert calls == []


def test_a_processed_recording_says_its_title_and_link(monkeypatch):
    monkeypatch.setenv("PLAUD_NOTIFY_PROCESSED", "1")
    calls = _sent(monkeypatch)

    notify.notify_processed(
        _report(("Weekly sync", "https://www.notion.so/abc")), token="t", chat_id="c")

    assert calls == ["✅ Plaud meeting processed: Weekly sync\nhttps://www.notion.so/abc"]


def test_each_recording_gets_its_own_line_and_no_link_means_no_link_row(monkeypatch):
    monkeypatch.setenv("PLAUD_NOTIFY_PROCESSED", "true")
    calls = _sent(monkeypatch)

    notify.notify_processed(
        _report(("First", "https://www.notion.so/one"), ("Kept local", None)),
        token="t", chat_id="c")

    assert calls == [
        "✅ Plaud meeting processed: First\nhttps://www.notion.so/one",
        "✅ Plaud meeting processed: Kept local",
    ]


def test_a_run_with_nothing_new_says_nothing(monkeypatch):
    monkeypatch.setenv("PLAUD_NOTIFY_PROCESSED", "1")
    calls = _sent(monkeypatch)

    notify.notify_processed(_report(), token="t", chat_id="c")

    assert calls == []


# ---- reconcile hands over the title and link --------------------------------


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


class _OneRecording:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def list_recordings(self):
        return iter([{"id": "f_new", "title": "2026-11-28 10:02", "duration_ms": 600_000,
                      "recorded_at": "2026-11-28T04:32:00Z", "is_trash": False}])


def test_reconcile_reports_the_summary_title_and_the_page_link(tmp_path, monkeypatch):
    monkeypatch.setattr(reconcile_mod, "PlaudClient", _OneRecording)
    monkeypatch.setattr(
        reconcile_mod, "process_recording",
        lambda rid, *a, **k: SimpleNamespace(
            title="Budget review with Asha", source_url="https://www.notion.so/abc"))

    report = reconcile_mod.reconcile(_settings(tmp_path))

    assert report.processed == ["f_new"]
    assert report.processed_meetings == [
        ("Budget review with Asha", "https://www.notion.so/abc")]


def test_without_a_summary_title_it_falls_back_to_plauds_name(tmp_path, monkeypatch):
    monkeypatch.setattr(reconcile_mod, "PlaudClient", _OneRecording)
    monkeypatch.setattr(reconcile_mod, "process_recording", lambda rid, *a, **k: None)

    report = reconcile_mod.reconcile(_settings(tmp_path))

    assert report.processed_meetings == [("2026-11-28 10:02", None)]
