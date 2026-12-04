"""Local voiceprint library — named speaker embeddings, kept on-disk (private).

Stores one running-average embedding per known person. Matching a new speaker's
embedding against the library (cosine) is what turns SPEAKER_00 into a real name.
Biometric data: never leaves the machine.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np

_SCHEMA = """
CREATE TABLE IF NOT EXISTS voiceprints (
    name       TEXT PRIMARY KEY,
    embedding  BLOB NOT NULL,   -- float32 bytes, L2-normalised (running average)
    n          INTEGER NOT NULL DEFAULT 1,  -- how many samples averaged in
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS prototypes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    embedding  BLOB NOT NULL    -- float32 bytes, L2-normalised (one raw sample)
);
CREATE INDEX IF NOT EXISTS idx_prototypes_name ON prototypes (name);
"""


def _norm(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(v)
    return v / n if n else v


def cosine(a, b) -> float:
    a, b = _norm(np.asarray(a)), _norm(np.asarray(b))
    return float(np.dot(a, b))


class VoiceprintStore:
    def __init__(self, db_path: Path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the credential-free viewer opens a short-lived
        # store from FastAPI's threadpool (mirrors NotesStore). Writes are serialized
        # by a lock in the caller.
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def enroll(self, name: str, embedding) -> int:
        """Add a sample for `name`: keep the raw embedding as its own prototype
        (so matching can compare against each acoustic condition separately) and
        also fold it into the running-average centroid (a stable fallback).
        Returns the inserted prototype's rowid so the caller can undo the enroll."""
        new = _norm(embedding)
        cur = self._conn.execute(
            "INSERT INTO prototypes (name, embedding) VALUES (?, ?)", (name, new.tobytes())
        )
        proto_id = cur.lastrowid
        row = self._conn.execute(
            "SELECT embedding, n FROM voiceprints WHERE name = ?", (name,)
        ).fetchone()
        if row:
            old = np.frombuffer(row["embedding"], dtype=np.float32)
            n = row["n"]
            avg = _norm((old * n + new) / (n + 1))
            self._conn.execute(
                "UPDATE voiceprints SET embedding=?, n=?, updated_at=datetime('now') WHERE name=?",
                (avg.tobytes(), n + 1, name),
            )
        else:
            self._conn.execute(
                "INSERT INTO voiceprints (name, embedding, n) VALUES (?, ?, 1)",
                (name, new.tobytes()),
            )
        self._conn.commit()
        return proto_id

    def recompute_centroid(self, name: str) -> None:
        """Rebuild `name`'s centroid from its surviving prototypes (or drop the
        voiceprint row if none remain). Used to recover from a bad enroll."""
        rows = self._conn.execute(
            "SELECT embedding FROM prototypes WHERE name = ?", (name,)
        ).fetchall()
        if not rows:
            self._conn.execute("DELETE FROM voiceprints WHERE name = ?", (name,))
            self._conn.commit()
            return
        vecs = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
        avg = _norm(np.mean(vecs, axis=0))
        self._conn.execute(
            "UPDATE voiceprints SET embedding=?, n=?, updated_at=datetime('now') WHERE name=?",
            (avg.tobytes(), len(rows), name),
        )
        self._conn.commit()

    def delete_prototype(self, proto_id: int) -> None:
        row = self._conn.execute(
            "SELECT name FROM prototypes WHERE id = ?", (proto_id,)
        ).fetchone()
        if not row:
            return
        name = row["name"]
        self._conn.execute("DELETE FROM prototypes WHERE id = ?", (proto_id,))
        self._conn.commit()
        self.recompute_centroid(name)

    #: Minimum lead the winner must have over the runner-up name. See `match`.
    DEFAULT_MARGIN = 0.03

    def match(
        self, embedding, *, threshold: float = 0.5, margin: float | None = None
    ) -> tuple[str | None, float]:
        """Best-matching name above threshold, with its cosine score.

        Each name is scored as ``max(best prototype, centroid)``. Prototypes (raw
        samples) catch a voice recorded in a different acoustic condition by
        comparing it to the closest enrolled sample; the centroid catches the
        opposite case, where averaging cancels condition-specific noise that is
        present in *every* individual sample. This used to be prototypes-only,
        with the centroid consulted solely for legacy names that had no prototype
        rows — on 2026-10-07 that cost a real match: Sonia's best prototype scored
        0.7411 against the 0.75 gate while her centroid scored 0.7939, so she was
        published as "Guest 1".

        Taking the max alone would trade that recall for a precision loss, which
        the standing rule forbids (a borderline voice must become a Guest, never a
        wrong name). Leave-one-out over the 52-prototype library showed it gains 4
        correct matches at 0.75 but also admits one: a different Sonia sample
        scores 0.7540 against *Neha Aggrawal*'s centroid while Sonia's own basis
        reaches only 0.7411. So the winner must additionally lead the runner-up
        name by `margin`. On that library the single false accept leads by 0.0129
        and the thinnest genuine match by 0.0340, so any margin in between
        separates them; 0.03 is chosen near the top of that band because the
        failure it guards against (a wrong name) is worse than the one it causes
        (a Guest). Net at 0.75: 31 -> 35 correct, 0 false accepts either way, and
        no match that the old rule accepted is lost.

        That band rests on one discriminating sample, so re-run the sweep as the
        library grows. `margin=0.0` restores a pure threshold test.

        Returns ``(None, best_score)`` when nothing qualifies — the score is still
        reported so callers can show how close a Guest came.
        """
        if margin is None:
            margin = self.DEFAULT_MARGIN
        q = _norm(embedding)
        best: dict[str, float] = {}
        for table in ("prototypes", "voiceprints"):
            for row in self._conn.execute(f"SELECT name, embedding FROM {table}"):
                score = float(np.dot(q, np.frombuffer(row["embedding"], dtype=np.float32)))
                if score > best.get(row["name"], -1.0):
                    best[row["name"]] = score

        ranked = sorted(best.items(), key=lambda kv: kv[1], reverse=True)
        if not ranked:
            return None, -1.0
        best_name, best_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else -1.0
        if best_score >= threshold and (best_score - runner_up) >= margin:
            return best_name, best_score
        return None, best_score

    def rename(self, old: str, new: str) -> None:
        """Rename a voiceprint. If `new` already exists, merge the two (weighted
        average) — handles 'Speaker A and Speaker E are both Rajeev'."""
        o = self._conn.execute(
            "SELECT embedding, n FROM voiceprints WHERE name = ?", (old,)
        ).fetchone()
        if not o:
            return
        existing = self._conn.execute(
            "SELECT embedding, n FROM voiceprints WHERE name = ?", (new,)
        ).fetchone()
        if existing:
            a = np.frombuffer(o["embedding"], dtype=np.float32)
            b = np.frombuffer(existing["embedding"], dtype=np.float32)
            na, nb = o["n"], existing["n"]
            merged = _norm((a * na + b * nb) / (na + nb))
            self._conn.execute(
                "UPDATE voiceprints SET embedding=?, n=?, updated_at=datetime('now') WHERE name=?",
                (merged.tobytes(), na + nb, new),
            )
            self._conn.execute("DELETE FROM voiceprints WHERE name = ?", (old,))
        else:
            self._conn.execute(
                "UPDATE voiceprints SET name=?, updated_at=datetime('now') WHERE name=?",
                (new, old),
            )
        # prototypes follow the name in both cases (rename or merge into `new`)
        self._conn.execute("UPDATE prototypes SET name=? WHERE name=?", (new, old))
        self._conn.commit()

    def names(self) -> list[tuple[str, int]]:
        return [
            (r["name"], r["n"])
            for r in self._conn.execute("SELECT name, n FROM voiceprints ORDER BY n DESC")
        ]

    def close(self) -> None:
        self._conn.close()
