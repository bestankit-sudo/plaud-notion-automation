"""Reconciler — process every recording that isn't in the ledger yet.

Shared by two callers:
  * back-catalog extraction (one-off catch-up over history)
  * boot/login catch-up (clear anything synced while the Mac slept)

Idempotent: a recording already marked 'processed' is skipped.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .config import Settings
from .ledger import Ledger
from .pipeline import process_recording
from .plaud import PlaudAuthError, PlaudClient, PlaudError, PlaudUnavailable
from .voiceprints import VoiceprintStore

# Seconds to wait before the 2nd and 3rd try at Plaud's listing within a run.
LIST_RETRY_WAITS_S = (20, 60)


@dataclass
class ReconcileReport:
    processed: list[str] = field(default_factory=list)
    # (title, link) of each recording in `processed`, in the same order -- what
    # the optional "processed" note says (notify.notify_processed). The link is
    # None when the destination has no page to open.
    processed_meetings: list[tuple[str, str | None]] = field(default_factory=list)
    skipped_done: list[str] = field(default_factory=list)
    skipped_short: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"processed={len(self.processed)} "
            f"already={len(self.skipped_done)} "
            f"short={len(self.skipped_short)} "
            f"failed={len(self.failed)}"
        )


def _list_recordings(on_event, sleep) -> list[dict]:
    """Plaud's listing, tried a few times before the run gives up on it.

    Everything that has failed here was passing -- the server slow to come up
    on a stalled Mac, a DNS or connection blip -- and a run that dies on the
    first one loses half an hour and pages for nothing. A fresh server is
    started for each try. Still failing after the last one is an outage
    (PlaudUnavailable), which the caller treats as "try again next run".
    """
    tries = len(LIST_RETRY_WAITS_S) + 1
    for wait in (*LIST_RETRY_WAITS_S, None):
        try:
            with PlaudClient() as r:
                return list(r.list_recordings())
        except PlaudAuthError:
            raise  # waiting does not log anyone back in
        except PlaudError as e:
            if wait is None:
                raise PlaudUnavailable(f"Plaud unreachable after {tries} tries: {e}") from e
            on_event(f"plaud not reachable ({e}); retrying in {wait}s")
            sleep(wait)


def reconcile(
    settings: Settings,
    *,
    parent_page_id: str | None = None,
    min_dur_s: int = 60,
    limit: int | None = None,
    on_event=lambda msg: None,
    sleep=time.sleep,
) -> ReconcileReport:
    store = VoiceprintStore(settings.state_dir / "voiceprints.db")
    ledger = Ledger(settings.state_dir / "ledger.db")
    report = ReconcileReport()
    skip = settings.skip_recordings()

    recordings = _list_recordings(on_event, sleep)

    count = 0
    for rec in recordings:
        # Back-catalog recordings stay filed under their Riffado-era id.
        rid = ledger.key_for(rec["id"])
        title = rec.get("title") or rid
        if rid in skip or rec["id"] in skip:
            report.skipped_short.append(rid)
            continue
        existing = ledger.get(rid)
        if existing and existing.status == "processed":
            report.skipped_done.append(rid)
            continue
        if (rec.get("duration_ms") or 0) / 1000 < min_dur_s or rec.get("is_trash"):
            report.skipped_short.append(rid)
            continue
        if limit is not None and count >= limit:
            break
        count += 1
        try:
            on_event(f"processing {title[:60]}")
            meeting = process_recording(
                rid, settings, store=store, ledger=ledger,
                parent_page_id=parent_page_id, write=True,
            )
            report.processed.append(rid)
            # The summary's title once there is one, else the name Plaud lists.
            report.processed_meetings.append(
                (getattr(meeting, "title", None) or title,
                 getattr(meeting, "source_url", None))
            )
            on_event(f"  -> done: {title[:60]}")
        except Exception as e:  # noqa: BLE001 - record and continue
            ledger.upsert(rid, status="failed")
            report.failed.append((rid, str(e)))
            on_event(f"  -> FAILED {title[:50]}: {e}")

    store.close()
    ledger.close()
    return report
