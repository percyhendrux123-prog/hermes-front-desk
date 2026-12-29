"""Durable escalation store (SQLite). One row per escalation key, ever."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key           TEXT NOT NULL UNIQUE,
    category      TEXT NOT NULL,
    level         TEXT NOT NULL,
    override      INTEGER NOT NULL DEFAULT 0,
    title         TEXT NOT NULL,
    detail        TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    ref           TEXT NOT NULL DEFAULT '',
    person        TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,      -- pending | handled | notify | digest | logged | suppressed | delivered | dropped
    decided_by    TEXT NOT NULL DEFAULT '',
    note          TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL,
    woke_at       REAL,
    shown_at      REAL,
    notified_at   REAL,
    channel       TEXT NOT NULL DEFAULT '',
    attempts      INTEGER NOT NULL DEFAULT 0,
    briefed_at    REAL,               -- a handled money/approval item shown in a morning brief
    tier          TEXT,               -- 'T2' = needs the boss; held until his words are quoted
    repinged_at   REAL,               -- the one 4 h re-ping of an unanswered T2 item
    answered_at   REAL,               -- when the boss's answer was quoted on the event
    answer_quote  TEXT                -- the boss's own words
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (      -- support promise timers (support.py)
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    ref                 TEXT NOT NULL UNIQUE,
    tier                TEXT NOT NULL,      -- agent | owner
    title               TEXT NOT NULL,
    created_at          REAL NOT NULL,
    ack_due             REAL NOT NULL,
    acked_at            REAL,
    resolve_due         REAL NOT NULL,
    resolved_at         REAL,
    ack_breached_at     REAL,
    resolve_breached_at REAL,
    event_id            INTEGER,
    note                TEXT NOT NULL DEFAULT ''
);
"""


NULLABLE_COLS = (("tier", "TEXT"), ("repinged_at", "REAL"), ("answered_at", "REAL"), ("answer_quote", "TEXT"))


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(events)")}
            if "briefed_at" not in cols:  # a desk.db made by 0.1.0: its handled items are history
                c.execute("ALTER TABLE events ADD COLUMN briefed_at REAL")
                c.execute("UPDATE events SET briefed_at = created_at WHERE status = 'handled'")
            for col, kind in NULLABLE_COLS:  # nullable, harmless if the code is reverted
                if col not in cols:
                    c.execute(f"ALTER TABLE events ADD COLUMN {col} {kind}")

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(str(self.path), timeout=1.0, isolation_level=None)  # short: hooks read this too
        try:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            yield c
        finally:
            c.close()

    # -- kv -----------------------------------------------------------------
    def get(self, k: str, default: Any = None) -> Any:
        with self._conn() as c:
            r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def put(self, k: str, v: Any) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    # -- events -------------------------------------------------------------
    def add(self, *, key: str, category: str, level: str, override: bool, title: str, detail: str,
            source: str, ref: str, person: str, status: str, now: float,
            tier: Optional[str] = None) -> Optional[int]:
        """Insert; return the new id, or None when this key was seen before (dedupe)."""
        with self._lock, self._conn() as c:
            cur = c.execute(
                """INSERT OR IGNORE INTO events(key,category,level,override,title,detail,source,ref,person,
                   status,created_at,tier) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, category, level, int(override), title[:300], detail[:1000], source, ref, person, status, now,
                 tier),
            )
            return cur.lastrowid if cur.rowcount == 1 else None

    def row(self, event_id: int) -> Optional[sqlite3.Row]:
        with self._conn() as c:
            return c.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()

    def rows(self, where: str = "1=1", params: tuple = ()) -> list[sqlite3.Row]:
        with self._conn() as c:
            return list(c.execute(f"SELECT * FROM events WHERE {where} ORDER BY id", params))

    def transition(self, event_id: int, from_status: tuple, **fields: Any) -> bool:
        """Compare-and-set on status: True only for the one caller that moved it."""
        sets = ",".join(f"{k}=?" for k in fields)
        marks = ",".join("?" for _ in from_status)
        with self._lock, self._conn() as c:
            cur = c.execute(
                f"UPDATE events SET {sets} WHERE id=? AND status IN ({marks})",
                (*fields.values(), event_id, *from_status),
            )
            return cur.rowcount == 1

    def claim(self, event_id: int, column: str, now: float) -> bool:
        """Set a once-only timestamp column (woke_at, repinged_at). True only for the first caller."""
        assert column in ("woke_at", "repinged_at")
        with self._lock, self._conn() as c:
            cur = c.execute(f"UPDATE events SET {column}=? WHERE id=? AND {column} IS NULL", (now, event_id))
            return cur.rowcount == 1

    def release(self, event_id: int, column: str) -> None:
        """Undo a claim whose work failed (a re-ping that didn't send), so a later pass retries."""
        assert column in ("repinged_at",)
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE events SET {column}=NULL WHERE id=?", (event_id,))

    def answer(self, event_id: int, quote: str, now: float, note: str = "") -> bool:
        """The boss's words quoted on a T2 event closes it. True only for the first answer."""
        with self._lock, self._conn() as c:
            cur = c.execute(
                """UPDATE events SET answered_at=?, answer_quote=?, status='handled', decided_by='owner_quote',
                   note=CASE WHEN ?='' THEN note ELSE ? END WHERE id=? AND answered_at IS NULL""",
                (now, quote[:2000], note, note[:500], event_id))
            return cur.rowcount == 1

    def close_t2_card_gone(self, event_id: int, card_status: str, now: float) -> bool:
        """the card behind a T2 item is done or archived, so the item is off the boss's list.
        Marked by decided_by='card_<status>' with no quote (it is not his answer). First caller wins."""
        with self._lock, self._conn() as c:
            cur = c.execute(
                """UPDATE events SET answered_at=?, status='handled', decided_by=?,
                   note=? WHERE id=? AND answered_at IS NULL""",
                (now, f"card_{card_status}", f"card {card_status} on the board; T2 cleared, no re-ping",
                 event_id))
            return cur.rowcount == 1

    # -- tickets --------------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._conn() as c:
            return list(c.execute(sql, params))

    def execute(self, sql: str, params: tuple = ()) -> int:
        """One write; returns rowcount (or lastrowid for an INSERT that added a row)."""
        with self._lock, self._conn() as c:
            cur = c.execute(sql, params)
            if sql.lstrip().upper().startswith("INSERT"):
                return cur.lastrowid if cur.rowcount == 1 else 0
            return cur.rowcount

    def touch(self, ids: list[int], column: str, now: float) -> None:
        assert column in ("shown_at", "briefed_at")
        if not ids:
            return
        with self._lock, self._conn() as c:
            c.executemany(f"UPDATE events SET {column}=? WHERE id=?", [(now, i) for i in ids])
