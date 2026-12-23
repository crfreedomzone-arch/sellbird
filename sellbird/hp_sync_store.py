"""Persists the HP sync journal: the last successful sync and one row per attempt.

Writes to hp_sync_state and hp_sync_log (migration v30). It never sends anything.
Error text is stored as a fixed category, never the raw message, so a token or a
URL that ends up in an exception cannot reach the database.

A failure to write here is swallowed by the caller on purpose: it must not turn
a verified sync into a block, and the in-memory freshness still applies. It is
reported through the return value of record() instead.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

LAST_SUCCESS_KEY = "last_success"
ERROR_CATEGORY = "sync_error"


class HpSyncStore:
    def __init__(self, db_path: str):
        self.db_path = db_path

    def record(self, *, ok: bool, stops_applied: int, when: datetime, error: str = "") -> bool:
        """Log one attempt. On success also move the last-success stamp. Returns False if the write failed."""
        stamp = when.astimezone(timezone.utc).isoformat()
        category = "" if ok else ERROR_CATEGORY
        try:
            con = sqlite3.connect(self.db_path)
            try:
                with con:
                    con.execute(
                        "INSERT INTO hp_sync_log (attempted_at, ok, stops_applied, error) VALUES (?, ?, ?, ?)",
                        (stamp, 1 if ok else 0, max(0, int(stops_applied)), category))
                    if ok:
                        con.execute(
                            "INSERT INTO hp_sync_state (key, value, updated_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                            (LAST_SUCCESS_KEY, stamp, stamp))
            finally:
                con.close()
        except sqlite3.Error:
            return False
        return True

    def last_success(self) -> datetime | None:
        """The stored last successful sync, timezone-aware, or None if never recorded or unreadable."""
        try:
            con = sqlite3.connect(self.db_path)
            try:
                row = con.execute("SELECT value FROM hp_sync_state WHERE key = ?", (LAST_SUCCESS_KEY,)).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return None
        if not row:
            return None
        try:
            moment = datetime.fromisoformat(row[0])
        except (TypeError, ValueError):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
