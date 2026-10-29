"""Local SQLite ledger — idempotency + processing state, kept local for privacy.

One row per recording. The Notion writer consults this to update the existing
page on reruns rather than creating duplicates.

Recordings are keyed by their Plaud id, except the back catalog processed while
Riffado was the source (before 2026-10-28): those keep their Riffado id as the
key -- every cache file, labelmap and Notion ref is filed under it -- and
``source_ids`` maps their Plaud id onto it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (
    recording_id    TEXT PRIMARY KEY,
    notion_page_id  TEXT,
    processing_hash TEXT,
    status          TEXT NOT NULL DEFAULT 'pending',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS destination_refs (
    recording_id TEXT NOT NULL,
    destination  TEXT NOT NULL,
    ref          TEXT NOT NULL,
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (recording_id, destination)
);
CREATE TABLE IF NOT EXISTS source_ids (
    source_id    TEXT PRIMARY KEY,
    recording_id TEXT NOT NULL UNIQUE
);
"""


@dataclass
class LedgerRow:
    recording_id: str
    notion_page_id: str | None
    processing_hash: str | None
    status: str


class Ledger:
    def __init__(self, db_path: Path):
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def get(self, recording_id: str) -> LedgerRow | None:
        cur = self._conn.execute(
            "SELECT recording_id, notion_page_id, processing_hash, status "
            "FROM processed WHERE recording_id = ?",
            (recording_id,),
        )
        row = cur.fetchone()
        return LedgerRow(**row) if row else None

    def upsert(
        self,
        recording_id: str,
        *,
        notion_page_id: str | None = None,
        processing_hash: str | None = None,
        status: str = "processed",
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO processed (recording_id, notion_page_id, processing_hash, status)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(recording_id) DO UPDATE SET
                notion_page_id  = excluded.notion_page_id,
                processing_hash = excluded.processing_hash,
                status          = excluded.status,
                updated_at      = datetime('now')
            """,
            (recording_id, notion_page_id, processing_hash, status),
        )
        self._conn.commit()

    def get_ref(self, recording_id: str, destination: str) -> str | None:
        cur = self._conn.execute(
            "SELECT ref FROM destination_refs WHERE recording_id = ? AND destination = ?",
            (recording_id, destination),
        )
        row = cur.fetchone()
        return row["ref"] if row else None

    def set_ref(self, recording_id: str, destination: str, ref: str) -> None:
        self._conn.execute(
            """
            INSERT INTO destination_refs (recording_id, destination, ref)
            VALUES (?, ?, ?)
            ON CONFLICT(recording_id, destination) DO UPDATE SET
                ref        = excluded.ref,
                updated_at = datetime('now')
            """,
            (recording_id, destination, ref),
        )
        self._conn.commit()

    def key_for(self, source_id: str) -> str:
        """Ledger key for a recording as Plaud names it: its Riffado-era id if
        it was processed before the switch, else the Plaud id itself."""
        row = self._conn.execute(
            "SELECT recording_id FROM source_ids WHERE source_id = ?", (source_id,)
        ).fetchone()
        return row["recording_id"] if row else source_id

    def source_id_for(self, recording_id: str) -> str:
        """Inverse of key_for: the id to ask Plaud for."""
        row = self._conn.execute(
            "SELECT source_id FROM source_ids WHERE recording_id = ?", (recording_id,)
        ).fetchone()
        return row["source_id"] if row else recording_id

    def set_source_id(self, source_id: str, recording_id: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO source_ids (source_id, recording_id) VALUES (?, ?)",
            (source_id, recording_id),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
