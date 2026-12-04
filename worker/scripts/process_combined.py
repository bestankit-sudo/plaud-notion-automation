"""One meeting split across several Plaud recordings -> one Notion page.

    PYTHONPATH=src .venv/bin/python scripts/process_combined.py <id> <id> [<id> ...]

Downloads each recording, joins the audio in recording order, and runs the
normal pipeline once on the result. The page is filed under the longest
recording's id, dated from the first recording's start, with the summed
duration. The other ids are marked processed against the same page.

Add every id to state/skip_recordings.txt first, or the scheduled run may
publish the long part on its own before this finishes. Takes the same run lock
as the launchd job.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from plaud_worker.config import Settings
from plaud_worker.ffmpeg_bin import ensure_ffmpeg
from plaud_worker.ledger import Ledger
from plaud_worker.pipeline import process_recording
from plaud_worker.plaud import PlaudClient
from plaud_worker.runlock import AlreadyRunning, run_lock
from plaud_worker.voiceprints import VoiceprintStore


def _start(rec: dict) -> datetime:
    return datetime.fromisoformat(rec["recorded_at"].replace("Z", "+00:00"))


def join_audio(ffmpeg: str, parts: list[Path], dest: Path) -> None:
    """Concatenate `parts` in order into one Ogg Opus file at `dest` (named
    .mp3 like every other recording; ffmpeg reads it by content)."""
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for p in parts:
        args += ["-i", str(p)]
    norm = "".join(
        f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=mono[a{i}];"
        for i in range(len(parts))
    )
    inputs = "".join(f"[a{i}]" for i in range(len(parts)))
    args += [
        "-filter_complex", f"{norm}{inputs}concat=n={len(parts)}:v=0:a=1[out]",
        "-map", "[out]", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", str(dest),
    ]
    subprocess.run(args, check=True)


def main() -> None:
    ids = sys.argv[1:]
    if len(ids) < 2:
        raise SystemExit("usage: process_combined.py <id> <id> [<id> ...]")
    s = Settings.load()
    store = VoiceprintStore(s.state_dir / "voiceprints.db")
    ledger = Ledger(s.state_dir / "ledger.db")

    try:
        with run_lock(s.state_dir):
            t0 = time.time()
            with PlaudClient() as r, tempfile.TemporaryDirectory() as tmp:
                recs = sorted(((rid, r.get_recording(rid)) for rid in ids),
                              key=lambda x: _start(x[1]))
                primary = max(recs, key=lambda x: x[1].get("duration_ms") or 0)[0]
                dest = s.state_dir / "audio" / f"{primary}.mp3"
                dest.parent.mkdir(parents=True, exist_ok=True)
                parts = []
                for rid, rec in recs:
                    p = Path(tmp) / f"{rid}.ogg"
                    r.download_audio(rid, str(p))
                    parts.append(p)
                    print(f"part {rid}: {rec['recorded_at']} "
                          f"{(rec.get('duration_ms') or 0) / 1000:.1f}s")
                ffmpeg = ensure_ffmpeg(s.state_dir) or "ffmpeg"
                join_audio(ffmpeg, parts, dest)

            first = recs[0][1]
            combined = {
                "title": dict(recs)[primary].get("title") or first.get("title"),
                "recorded_at": first["recorded_at"],
                "duration_ms": sum(rec.get("duration_ms") or 0 for _, rec in recs),
            }
            print(f"joined {len(parts)} parts -> {dest} ({combined['duration_ms'] / 60000:.1f} min)")
            meeting = process_recording(primary, s, store=store, ledger=ledger,
                                        write=True, recording=combined)
            row = ledger.get(primary)
            page_id = row.notion_page_id if row else None
            for rid, _ in recs:
                if rid != primary:
                    ledger.upsert(rid, notion_page_id=page_id, status="processed")
            elapsed = time.time() - t0
    except AlreadyRunning as e:
        raise SystemExit(f"{e} — not starting a second pipeline")

    print(f"\nprocessed in {elapsed:.0f}s")
    print("title:", meeting.title)
    print("participants:", [a.name for a in meeting.attendees])
    print("page:", meeting.source_url)


if __name__ == "__main__":
    main()
