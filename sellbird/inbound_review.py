"""Read-only review of inbound texts that were kept because their number could not be
normalised (status "review", see sellbird/texting.py read_inbound).

Nothing here approves, blocks, cancels, sends or writes. A "possible STOP" is a
text that looks like an opt-out from a number Sellbird could not recognise: it is a
request for a person to decide, never a confirmed block."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

POSSIBLE_STOP_PREFIX = "possible STOP"
NOT_A_BLOCK = ("A possible STOP from a number Sellbird could not recognise is NOT a block. "
               "Nothing is blocked, and no contact is matched, until a person decides.")


def _read_only(db_path: str) -> sqlite3.Connection:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    return con


def _day_bounds(since: str | None, until: str | None) -> tuple[str | None, str | None]:
    """Inclusive days YYYY-MM-DD, turned into a half-open ISO range on created_at."""
    lo = hi = None
    if since:
        lo = datetime.combine(date.fromisoformat(since), time.min).isoformat()
    if until:
        hi = (datetime.combine(date.fromisoformat(until), time.min) + timedelta(days=1)).isoformat()
    return lo, hi


def list_review(db_path: str, *, since: str | None = None, until: str | None = None,
                only_possible_stop: bool = False, limit: int = 200) -> list[dict]:
    """Inbound texts in review, oldest first. Only these columns: no name, no company."""
    lo, hi = _day_bounds(since, until)
    sql = ("SELECT id, created_at, phone, provider_sid, body, error FROM texts "
           "WHERE status = 'review' AND direction = 'in'")
    params: list = []
    if lo:
        sql += " AND created_at >= ?"
        params.append(lo)
    if hi:
        sql += " AND created_at < ?"
        params.append(hi)
    if only_possible_stop:
        sql += " AND error LIKE ?"
        params.append(POSSIBLE_STOP_PREFIX + "%")
    sql += " ORDER BY created_at, rowid LIMIT ?"
    params.append(int(limit))
    con = _read_only(db_path)
    try:
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()
    return [{
        "id": r["id"],
        "received": r["created_at"],
        "phone": r["phone"] or "(no number)",
        "provider_sid": r["provider_sid"],
        "body": r["body"],
        "reason": r["error"],
        "possible_stop": str(r["error"] or "").startswith(POSSIBLE_STOP_PREFIX),
    } for r in rows]


def format_rows(rows: list[dict]) -> str:
    if not rows:
        return "  No inbound texts waiting for review.\n"
    out = []
    for r in rows:
        tag = "  POSSIBLE STOP (not a block)" if r["possible_stop"] else ""
        out.append(f"  {r['id']}  {r['received']}{tag}")
        out.append(f"      number: {r['phone']}   sid: {r['provider_sid']}")
        out.append(f"      text:   {r['body']}")
        out.append(f"      reason: {r['reason']}")
    out.append("")
    out.append(f"  {NOT_A_BLOCK}")
    return "\n".join(out) + "\n"
