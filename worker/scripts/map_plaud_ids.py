"""One-time: file each Riffado-era recording under its Plaud id too.

    PYTHONPATH=src .venv/bin/python scripts/map_plaud_ids.py [--dry-run]

The worker now reads recordings from Plaud, whose ids differ from Riffado's.
Without this map, reconcile would see the whole back catalog as new and publish
every meeting to Notion a second time. A Riffado recording is the same as a
Plaud one when the start time (to the second, UTC) and duration_ms both match --
on 2026-10-28 that paired all 110 with no collisions. Any ambiguity aborts
before anything is written. Needs Riffado up; safe to rerun.
"""

from __future__ import annotations

import sys
from collections import Counter
from datetime import datetime, timezone

from plaud_worker.config import Settings
from plaud_worker.ledger import Ledger
from plaud_worker.plaud import PlaudClient
from plaud_worker.riffado import RiffadoClient


def _key(rec: dict) -> tuple[datetime, int | None]:
    t = datetime.fromisoformat(rec["recorded_at"].replace("Z", "+00:00"))
    return t.astimezone(timezone.utc).replace(microsecond=0), rec.get("duration_ms")


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    s = Settings.load()
    with RiffadoClient(s.riffado_base_url, s.riffado_api_key) as r:
        riffado = list(r.list_recordings())
    with PlaudClient() as p:
        plaud = list(p.list_recordings())

    for name, recs in (("riffado", riffado), ("plaud", plaud)):
        dupes = [k for k, n in Counter(_key(x) for x in recs).items() if n > 1]
        if dupes:
            raise SystemExit(f"{name}: {len(dupes)} recordings share a start+duration — "
                             f"can't pair them safely: {dupes[:3]}")

    by_key = {_key(x): x["id"] for x in plaud}
    pairs = [(by_key[_key(x)], x["id"]) for x in riffado if _key(x) in by_key]
    unpaired = [x["id"] for x in riffado if _key(x) not in by_key]
    print(f"riffado={len(riffado)} plaud={len(plaud)} paired={len(pairs)} "
          f"riffado-only={len(unpaired)} plaud-only={len(plaud) - len(pairs)}")
    for rid in unpaired:
        print("  no Plaud match for", rid)
    if dry_run:
        print("dry run — nothing written")
        return

    ledger = Ledger(s.state_dir / "ledger.db")
    for plaud_id, riffado_id in pairs:
        ledger.set_source_id(plaud_id, riffado_id)
    ledger.close()
    print(f"wrote {len(pairs)} mappings")


if __name__ == "__main__":
    main()
