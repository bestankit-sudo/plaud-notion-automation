"""launchd entry point: process any Plaud recording not yet in Notion.

Runs periodically and on load (boot/login). On a sleeping Mac, launchd defers the
interval and fires it on wake — so this doubles as the boot/wake catch-up: it
reads Plaud's cloud directly (via the Plaud MCP server) and reconciles anything
recorded while away into Notion. There is no sync step any more — Riffado, the
local mirror this used to poll, was dropped on 2026-10-28.

    PYTHONPATH=src .venv/bin/python scripts/sync_and_reconcile.py
"""

from __future__ import annotations

import sys
import time

from plaud_worker.config import Settings
from plaud_worker.notify import (
    clear_crash,
    notify_crash,
    notify_failures,
    notify_processed,
    notify_unreachable,
)
from plaud_worker.plaud import PlaudAuthError, PlaudUnavailable
from plaud_worker.reconcile import reconcile
from plaud_worker.relabel import drain_relabel_queue
from plaud_worker.runlock import AlreadyRunning, run_lock


def _log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _drain_and_reconcile(s: Settings):
    drained = drain_relabel_queue(s, on_event=_log)
    if drained:
        _log(f"relabel_queue: drained {drained} re-publish(es)")
    return reconcile(s, on_event=_log)


def main() -> None:
    s = Settings.load()

    # A manual run that outlives our 30-minute StartInterval must not get a
    # second pipeline started on top of it — that just halves GPU throughput on
    # the same recording. Bail out quietly; the holder is already doing the work.
    try:
        with run_lock(s.state_dir):
            report = _drain_and_reconcile(s)
    except AlreadyRunning as e:
        _log(f"{e} — skipping this run")
        return
    except PlaudAuthError as e:
        # The OAuth login the Plaud MCP server keeps has lapsed. Nothing here can
        # fix that headlessly -- it needs a browser -- so say exactly what to do.
        _log(f"plaud login lapsed: {e}")
        notify_crash(
            "Plaud login expired — log in to Plaud again: in worker/ run "
            "`PYTHONPATH=src .venv/bin/python scripts/plaud_login.py` and click "
            "Authorize in the browser (or use the setup wizard's Connect Plaud), "
            "then re-run",
            state_dir=s.state_dir,
            token=s.telegram_bot_token,
            chat_id=s.telegram_chat_id,
        )
        sys.exit(1)
    except PlaudUnavailable as e:
        # Plaud could not be reached even after retrying -- the network, Plaud
        # itself, or a Mac too stalled to start the server. The next run tries
        # again with nobody's help, so this is counted and only becomes an
        # alert once it has clearly outlasted a blip.
        _log(f"plaud unreachable, will try again next run: {e}")
        notify_unreachable(
            str(e),
            state_dir=s.state_dir,
            token=s.telegram_bot_token,
            chat_id=s.telegram_chat_id,
        )
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 - a dying run must alert, not vanish
        _log(f"run crashed: {type(e).__name__}: {e}")
        notify_crash(
            f"{type(e).__name__}: {e}",
            state_dir=s.state_dir,
            token=s.telegram_bot_token,
            chat_id=s.telegram_chat_id,
        )
        sys.exit(1)

    _log(f"reconcile done: {report.summary()}")
    # Ping Telegram on new failures (deduped); also clears recovered recordings.
    notify_failures(
        report,
        state_dir=s.state_dir,
        token=s.telegram_bot_token,
        chat_id=s.telegram_chat_id,
    )
    # Opt-in: one line per newly processed recording (title + page link).
    notify_processed(report, token=s.telegram_bot_token, chat_id=s.telegram_chat_id)
    clear_crash(state_dir=s.state_dir)
    if report.failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
