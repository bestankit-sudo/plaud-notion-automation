"""Best-effort Telegram alerts for the headless automation.

The launchd job fails silently — a broken run just writes ``failed=N`` to a log
nobody watches, so a stuck recording can sit for days unnoticed (it has, twice:
an ffmpeg PATH gap, then an ffmpeg dylib break). This pings a Telegram chat when
recordings fail.

Dedup matters: the reconciler retries failed recordings every 30 min, so a naive
alert would ping on every run. We track which (rid, error) we've already alerted
in ``state/telegram_alerted.json`` and only ping on *new* failures; a recording
that later succeeds is cleared so it re-alerts if it breaks again.

Egress note: this is a deliberate, minimal addition to the approved surface —
only the recording id and a trimmed error string leave the machine (no audio,
transcript, or speaker names). See the project's egress rules.

One opt-in widens that: with ``PLAUD_NOTIFY_PROCESSED=1`` in worker/.env each
newly processed recording also sends its title and the link to its page (see
``notify_processed``). It is off unless you turn it on, because a meeting title
is content, and the failure alerts above carry none.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

_API = "https://api.telegram.org"
# The launchd label for the kickstart hint in alerts. Defaults to the sanitized
# placeholder; set PLAUD_LAUNCHD_LABEL in worker/.env to your real label.
_DEFAULT_LABEL = "com.plaudautomation"


def send_telegram(
    text: str,
    *,
    token: str | None,
    chat_id: str | None,
    timeout: float = 10.0,
) -> bool:
    """POST one message to the bot. Returns True on success, False on any error.

    Best-effort by contract: a notification must never crash the automation, so
    every failure path (missing creds, network, non-200) returns False quietly.
    """
    if not token or not chat_id:
        return False
    try:
        resp = httpx.post(
            f"{_API}/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            timeout=timeout,
        )
        return resp.status_code == 200
    except Exception:  # noqa: BLE001 - best-effort, swallow everything
        return False


def notify_failures(
    report,
    *,
    state_dir: Path,
    token: str | None,
    chat_id: str | None,
) -> None:
    """Alert on newly-failed recordings, deduped against prior runs.

    Call this on every run (not just failing ones): a run with no failures still
    needs to clear recovered recordings from the dedup state so a future failure
    re-alerts. No-op if Telegram isn't configured.
    """
    alerted_path = state_dir / "telegram_alerted.json"
    try:
        alerted: dict[str, str] = (
            json.loads(alerted_path.read_text()) if alerted_path.exists() else {}
        )
    except Exception:  # noqa: BLE001 - corrupt state shouldn't block alerts
        alerted = {}

    # Recovered recordings: drop them so a later failure pings again.
    for rid in report.processed:
        alerted.pop(rid, None)

    # New = never alerted, or the error message changed since last alert.
    new = [(rid, err) for rid, err in report.failed if alerted.get(rid) != err]

    if new:
        n = len(new)
        lines = [f"⚠️ Plaud automation: {n} recording{'' if n == 1 else 's'} failed"]
        for rid, err in new:
            lines.append(f"• {rid}: {err[:180]}")
        label = os.getenv("PLAUD_LAUNCHD_LABEL", _DEFAULT_LABEL)
        lines.append(
            f"\nFix, then re-run:\nlaunchctl kickstart -k gui/$(id -u)/{label}"
        )
        # Only mark as alerted if the send actually went through, so a Telegram
        # outage means we retry next run rather than swallow the alert.
        if send_telegram("\n".join(lines), token=token, chat_id=chat_id):
            for rid, err in new:
                alerted[rid] = err

    # Persist dedup state (also commits the recovered-recording drops above).
    try:
        alerted_path.write_text(json.dumps(alerted))
    except Exception:  # noqa: BLE001 - best-effort
        pass


_ON = {"1", "true", "yes", "on"}


def notify_processed(report, *, token: str | None, chat_id: str | None) -> None:
    """Say that a recording was processed: its title and the link to its page.

    Opt-in (``PLAUD_NOTIFY_PROCESSED=1`` in worker/.env), since this is the one
    alert that carries a meeting title off the machine. One short message per
    recording, sent after the run. A recording is processed once, so there is
    nothing to dedupe; a send that fails is simply lost -- the page is in the
    destination either way, and a success note is not worth a retry queue.
    Re-publishes after a speaker rename never come through here.
    """
    if os.getenv("PLAUD_NOTIFY_PROCESSED", "").strip().lower() not in _ON:
        return
    for title, url in getattr(report, "processed_meetings", []):
        text = f"✅ Plaud meeting processed: {title[:200]}"
        if url:
            text += f"\n{url}"
        send_telegram(text, token=token, chat_id=chat_id)


_CRASH_KEY = "_run_crash"


def notify_crash(
    err: str,
    *,
    state_dir: Path,
    token: str | None,
    chat_id: str | None,
) -> None:
    """Alert that the run itself died, deduped on the error string.

    reconcile()/drain crash-loop every 30 min while the cause persists, so
    this pings once per distinct error, not 48 times a day. A later successful
    run calls clear_crash() so the next crash re-alerts. (Plaud merely being
    unreachable is not a crash: see notify_unreachable.)
    """
    alerted_path = state_dir / "telegram_alerted.json"
    try:
        alerted: dict[str, str] = (
            json.loads(alerted_path.read_text()) if alerted_path.exists() else {}
        )
    except Exception:  # noqa: BLE001 - corrupt state shouldn't block alerts
        alerted = {}
    short = err[:180]
    if alerted.get(_CRASH_KEY) == short:
        return
    label = os.getenv("PLAUD_LAUNCHD_LABEL", _DEFAULT_LABEL)
    text = (
        f"⚠️ Plaud automation: run CRASHED\n• {short}\n"
        f"\nFix, then re-run:\nlaunchctl kickstart -k gui/$(id -u)/{label}"
    )
    if send_telegram(text, token=token, chat_id=chat_id):
        alerted[_CRASH_KEY] = short
        try:
            alerted_path.write_text(json.dumps(alerted))
        except Exception:  # noqa: BLE001 - best-effort
            pass


_UNREACHABLE_KEY = "_plaud_unreachable_runs"
# What _CRASH_KEY holds once an outage has been alerted, so it pings once.
_UNREACHABLE_ALERTED = "plaud unreachable"
# Runs are 30 min apart: over an hour without Plaud before anyone is paged.
UNREACHABLE_RUNS_BEFORE_ALERT = 3


def notify_unreachable(
    err: str,
    *,
    state_dir: Path,
    token: str | None,
    chat_id: str | None,
) -> None:
    """Note one more run that could not reach Plaud; alert once it is an outage.

    A run that cannot reach Plaud has already retried, and the next run tries
    again without anyone's help -- so one such run (a network blip, the Mac
    stalled or offline) is not worth a page. Only when it has gone on for
    UNREACHABLE_RUNS_BEFORE_ALERT runs in a row is there something to look at.
    Pings once per outage; the next good run (clear_crash) resets the count.
    """
    alerted_path = state_dir / "telegram_alerted.json"
    try:
        alerted = json.loads(alerted_path.read_text()) if alerted_path.exists() else {}
    except Exception:  # noqa: BLE001 - corrupt state shouldn't block alerts
        alerted = {}
    try:
        runs = int(alerted.get(_UNREACHABLE_KEY, 0)) + 1
    except (TypeError, ValueError):
        runs = 1
    alerted[_UNREACHABLE_KEY] = runs

    if runs >= UNREACHABLE_RUNS_BEFORE_ALERT and alerted.get(_CRASH_KEY) != _UNREACHABLE_ALERTED:
        text = (
            f"⚠️ Plaud automation: can't reach Plaud — {runs} runs in a row\n"
            f"• {err[:180]}\n"
            "\nIt retries every run and catches up by itself once Plaud answers. "
            "If this Mac is online and it keeps going, see worker/state/automation.log"
        )
        # Marked only once sent: with the network down Telegram is down too,
        # and the alert should still go out when it comes back.
        if send_telegram(text, token=token, chat_id=chat_id):
            alerted[_CRASH_KEY] = _UNREACHABLE_ALERTED

    try:
        alerted_path.write_text(json.dumps(alerted))
    except Exception:  # noqa: BLE001 - best-effort
        pass


def clear_crash(*, state_dir: Path) -> None:
    """Drop the crash dedup key and the outage count after a successful run."""
    alerted_path = state_dir / "telegram_alerted.json"
    try:
        alerted = json.loads(alerted_path.read_text()) if alerted_path.exists() else {}
    except Exception:  # noqa: BLE001
        return
    if _CRASH_KEY in alerted or _UNREACHABLE_KEY in alerted:
        alerted.pop(_CRASH_KEY, None)
        alerted.pop(_UNREACHABLE_KEY, None)
        try:
            alerted_path.write_text(json.dumps(alerted))
        except Exception:  # noqa: BLE001
            pass
