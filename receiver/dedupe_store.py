"""Inbound queue for the standalone EZ Texting receiver (dedupe only, for now).

Table layout matches the existing inbound_queue on the HP (read-only check,
2026-12-21): id, dedupe_key UNIQUE, event_type, phone, message, received,
received_at, processed_at, status. Nothing here creates or alters that table
on a real server; the caller must pass a database that already has it.

Dedupe key: SHA-256 of the raw request body. The vendor documents no unique
event id (see the Sellbird audit, section 13.10), so an identical redelivery
is caught, while a redelivery with a different body is stored twice.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3

MAX_MESSAGE_CHARS = 1600


# Explicit keys come from a provider's own event id (Telnyx data.id). They always carry
# the provider prefix, so they can never equal an EZ Texting key (a 64-character hash).
EXPLICIT_PREFIXES = ("telnyx:",)
_EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def dedupe_key(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def explicit_key(prefix: str, event_id: str) -> str:
    """The stable key for a provider event, e.g. explicit_key("telnyx:", data.id).

    Raises ValueError for an unknown prefix or an empty, oversized or unsafe id."""
    if prefix not in EXPLICIT_PREFIXES:
        raise ValueError(f"unknown key prefix {prefix!r}")
    if not _EVENT_ID.fullmatch(str(event_id or "")):
        raise ValueError("event id must be 1 to 128 letters, digits, '-' or '_'")
    return prefix + str(event_id)


def _is_explicit(key: str) -> bool:
    return any(key.startswith(p) and _EVENT_ID.fullmatch(key[len(p):]) is not None
               for p in EXPLICIT_PREFIXES)


def enqueue(db_path: str, raw: bytes, *, event_type: str, phone: str, message: str,
            received: str, received_at: str, dedupe_id: str | None = None) -> str:
    """Store one callback. Returns "stored" or "duplicate".

    Without dedupe_id the key is the SHA-256 of the body (EZ Texting, unchanged).
    With dedupe_id, which must be an explicit key from explicit_key(), the key is that
    id: a redelivery with a different body is then a duplicate, and so is never acted on twice."""
    if dedupe_id is None:
        key = dedupe_key(raw)
    else:
        if not _is_explicit(dedupe_id):
            raise ValueError("dedupe_id must come from explicit_key()")
        key = dedupe_id
    con = sqlite3.connect(db_path)
    try:
        with con:
            cursor = con.execute(
                "INSERT OR IGNORE INTO inbound_queue "
                "(dedupe_key, event_type, phone, message, received, received_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                (key, event_type, phone, (message or "")[:MAX_MESSAGE_CHARS], received or "", received_at))
            return "stored" if cursor.rowcount == 1 else "duplicate"
    finally:
        con.close()
