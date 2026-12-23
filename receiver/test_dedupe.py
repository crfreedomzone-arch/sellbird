"""Dedupe and queue tests for receiver/queue.py, on a temporary database.

Creates its own copy of the inbound_queue table in a temp file, with the same
columns as the HP table. Never opens a real database. Fictional data only."""

import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from dedupe_store import dedupe_key, enqueue  # noqa: E402

DDL = """
CREATE TABLE inbound_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    phone TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    received TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    processed_at TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
)
"""

BODY = b'{"id":"128461504003","type":"inbound_text.received","message":"Thanks, got it!"}'


def _db(tmp_path):
    path = str(tmp_path / "queue.db")
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.commit()
    con.close()
    return path


def _rows(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT dedupe_key, status, message FROM inbound_queue ORDER BY id").fetchall()
    finally:
        con.close()


def _store(path, raw, message="Thanks, got it!"):
    return enqueue(path, raw, event_type="inbound_text.received", phone="+15551234567",
                   message=message, received="2026-11-05T18:26:42.117Z",
                   received_at="2026-12-21T10:00:00")


def test_first_delivery_is_stored_as_pending(tmp_path):
    path = _db(tmp_path)
    assert _store(path, BODY) == "stored"
    rows = _rows(path)
    assert rows == [(dedupe_key(BODY), "pending", "Thanks, got it!")]


def test_identical_redelivery_is_a_duplicate(tmp_path):
    path = _db(tmp_path)
    assert _store(path, BODY) == "stored"
    assert _store(path, BODY) == "duplicate"
    assert len(_rows(path)) == 1


def test_different_body_is_stored_again(tmp_path):
    # Documented limitation: no vendor event id, so a changed body is not deduped.
    path = _db(tmp_path)
    other = BODY.replace(b"128461504003", b"128461504004")
    assert _store(path, BODY) == "stored"
    assert _store(path, other) == "stored"
    assert len(_rows(path)) == 2


def test_message_is_capped(tmp_path):
    path = _db(tmp_path)
    long_body = b'{"n":"long"}'
    _store(path, long_body, message="x" * 5000)
    assert len(_rows(path)[0][2]) == 1600


def test_key_is_sha256_hex_of_raw_bytes():
    assert len(dedupe_key(BODY)) == 64
    assert dedupe_key(BODY) == dedupe_key(bytes(BODY))
    assert dedupe_key(BODY) != dedupe_key(BODY + b" ")


# ── Explicit provider keys (Telnyx: "telnyx:" + data.id) ──

import pytest  # noqa: E402

from dedupe_store import explicit_key  # noqa: E402

TELNYX_ID = "6f1c2a3e-9b7d-4c5a-8e21-0a1b2c3d4e5f"
TELNYX_BODY = b'{"data":{"id":"6f1c2a3e-9b7d-4c5a-8e21-0a1b2c3d4e5f","event_type":"message.received"}}'


def _store_telnyx(path, raw, event_id=TELNYX_ID, message="Sí, me interesa"):
    return enqueue(path, raw, event_type="in", phone="+15551234567", message=message,
                   received="2026-12-22T09:00:00Z", received_at="2026-12-22T09:00:01",
                   dedupe_id=explicit_key("telnyx:", event_id))


def test_telnyx_event_is_stored_once_under_its_event_id(tmp_path):
    path = _db(tmp_path)
    assert _store_telnyx(path, TELNYX_BODY) == "stored"
    assert _rows(path) == [(f"telnyx:{TELNYX_ID}", "pending", "Sí, me interesa")]


def test_a_telnyx_redelivery_with_a_different_body_is_a_duplicate(tmp_path):
    # Telnyx retries carry the same data.id but a different delivery attempt in meta.
    path = _db(tmp_path)
    retry = TELNYX_BODY.replace(b'"event_type"', b'"attempt":2,"event_type"')
    assert _store_telnyx(path, TELNYX_BODY) == "stored"
    assert _store_telnyx(path, retry) == "duplicate"
    assert len(_rows(path)) == 1


def test_two_telnyx_events_with_the_same_body_but_different_ids_are_two_rows(tmp_path):
    path = _db(tmp_path)
    other_id = "00000000-0000-4000-8000-000000000001"
    assert _store_telnyx(path, TELNYX_BODY) == "stored"
    assert _store_telnyx(path, TELNYX_BODY, event_id=other_id) == "stored"
    assert len(_rows(path)) == 2


def test_an_explicit_key_never_equals_an_ez_hash_key(tmp_path):
    path = _db(tmp_path)
    assert _store(path, BODY) == "stored"                 # EZ, hash of the body
    assert _store_telnyx(path, BODY) == "stored"          # Telnyx, same bytes, different key
    keys = {row[0] for row in _rows(path)}
    assert len(keys) == 2 and dedupe_key(BODY) in keys


@pytest.mark.parametrize("bad", ["", "   ", "a b", "x;DROP TABLE", "'quoted'", "é", "x" * 129])
def test_unsafe_or_empty_event_ids_are_refused(bad):
    with pytest.raises(ValueError):
        explicit_key("telnyx:", bad)


def test_an_unknown_prefix_is_refused():
    with pytest.raises(ValueError):
        explicit_key("hash:", TELNYX_ID)


def test_an_explicit_key_must_come_from_explicit_key(tmp_path):
    path = _db(tmp_path)
    with pytest.raises(ValueError):
        enqueue(path, BODY, event_type="in", phone="+15551234567", message="x",
                received="", received_at="2026-12-22T09:00:01", dedupe_id=dedupe_key(BODY))
    with pytest.raises(ValueError):
        enqueue(path, BODY, event_type="in", phone="+15551234567", message="x",
                received="", received_at="2026-12-22T09:00:01", dedupe_id="telnyx:bad id")
    assert _rows(path) == []


def test_ez_default_path_is_unchanged_without_dedupe_id(tmp_path):
    path = _db(tmp_path)
    assert _store(path, BODY) == "stored"
    assert _store(path, BODY) == "duplicate"
    assert _rows(path) == [(dedupe_key(BODY), "pending", "Thanks, got it!")]
