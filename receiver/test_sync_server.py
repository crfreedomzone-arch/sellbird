"""Tests for receiver/sync_server.py, in-process, with a temporary database.

No server is started and no port is opened. The real queue is never touched.
Fictional numbers only (+1555010xxxx)."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

from sync_server import create_app, ensure_tailscale_host  # noqa: E402

TOKEN = "s" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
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


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "queue.db")
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.commit()
    con.close()
    return path


_counter = {"n": 0}


def _insert(db, event_type, phone="+15550100001", status="pending", key=None):
    """Insert one queue row and return its id. Each row gets a unique key unless one is given."""
    _counter["n"] += 1
    dedupe = key or f"auto-{_counter['n']}"
    con = sqlite3.connect(db)
    try:
        with con:
            cursor = con.execute(
                "INSERT INTO inbound_queue (dedupe_key, event_type, phone, message, received, received_at, status) "
                "VALUES (?, ?, ?, 'hola', '', '2026-12-21T10:00:00', ?)",
                (dedupe, event_type, phone, status))
        return cursor.lastrowid
    finally:
        con.close()


@pytest.fixture
def client(db):
    return TestClient(create_app(db, TOKEN))


def _status(db, row_id):
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT status, processed_at FROM inbound_queue WHERE id = ?", (row_id,)).fetchone()
    finally:
        con.close()


# ── Address rule ──

def test_accepts_tailscale_address():
    ensure_tailscale_host("100.78.65.35")


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.217", "8.8.8.8", "crshomelab", "127.0.0.1"])
def test_refuses_anything_that_is_not_tailscale(host):
    with pytest.raises(ValueError):
        ensure_tailscale_host(host)


# ── Authentication ──

def test_no_token_is_401(client):
    assert client.get("/sync/pending").status_code == 401


def test_wrong_token_is_401(client):
    assert client.get("/sync/pending", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_token_without_bearer_prefix_is_401(client):
    assert client.get("/sync/pending", headers={"Authorization": TOKEN}).status_code == 401


def test_ack_also_requires_token(client, db):
    row = _insert(db, "in")
    assert client.post("/sync/ack", json={"ids": [row]}).status_code == 401
    assert _status(db, row)[0] == "pending"


def test_unconfigured_token_answers_503_everywhere(db):
    client = TestClient(create_app(db, ""))
    assert client.get("/sync/pending", headers=AUTH).status_code == 503
    assert client.post("/sync/ack", json={"ids": [1]}, headers=AUTH).status_code == 503


def test_short_token_counts_as_unconfigured(db):
    client = TestClient(create_app(db, "short"))
    assert client.get("/sync/pending", headers={"Authorization": "Bearer short"}).status_code == 503


# ── Pending ──

def test_returns_only_pending_rows_with_expected_fields(client, db):
    _insert(db, "in", key="a")
    _insert(db, "in", status="processed", key="b")
    response = client.get("/sync/pending", headers=AUTH)
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert set(rows[0]) == {"id", "dedupe_key", "event_type", "phone", "message", "received", "received_at"}


def test_stop_rows_come_first_even_past_the_limit(client, db):
    for i in range(5):
        _insert(db, "in", key=f"in{i}")
    stop_id = _insert(db, "stop", key="stop-late")
    rows = client.get("/sync/pending?limit=2", headers=AUTH).json()
    assert rows[0]["id"] == stop_id and rows[0]["event_type"] == "stop"
    assert len([r for r in rows if r["event_type"] != "stop"]) == 2


def test_all_stops_are_returned_even_when_more_than_limit(client, db):
    for i in range(4):
        _insert(db, "stop", key=f"s{i}")
    rows = client.get("/sync/pending?limit=1", headers=AUTH).json()
    assert len(rows) == 4 and all(r["event_type"] == "stop" for r in rows)


def test_others_come_in_id_order(client, db):
    ids = [_insert(db, "in", key=f"o{i}") for i in range(3)]
    rows = client.get("/sync/pending?limit=10", headers=AUTH).json()
    assert [r["id"] for r in rows] == ids


def test_limit_is_capped_at_200(client, db):
    for i in range(210):
        _insert(db, "in", key=f"c{i}")
    rows = client.get("/sync/pending?limit=5000", headers=AUTH).json()
    assert len(rows) == 200


def test_processed_rows_do_not_come_back(client, db):
    row = _insert(db, "in")
    client.post("/sync/ack", json={"ids": [row]}, headers=AUTH)
    assert client.get("/sync/pending", headers=AUTH).json() == []


def test_empty_queue_answers_empty_list(client):
    response = client.get("/sync/pending", headers=AUTH)
    assert response.status_code == 200 and response.json() == []


# ── ACK ──

def test_ack_marks_pending_rows_processed(client, db):
    row = _insert(db, "stop")
    response = client.post("/sync/ack", json={"ids": [row]}, headers=AUTH)
    assert response.json() == {"acked": 1}
    status, processed_at = _status(db, row)
    assert status == "processed" and processed_at


def test_repeated_ack_changes_nothing(client, db):
    row = _insert(db, "stop")
    client.post("/sync/ack", json={"ids": [row]}, headers=AUTH)
    response = client.post("/sync/ack", json={"ids": [row]}, headers=AUTH)
    assert response.json() == {"acked": 0}


def test_unknown_ids_are_ignored(client, db):
    row = _insert(db, "stop")
    response = client.post("/sync/ack", json={"ids": [row, 999999]}, headers=AUTH)
    assert response.status_code == 200 and response.json() == {"acked": 1}


def test_empty_ack_is_fine(client):
    response = client.post("/sync/ack", json={"ids": []}, headers=AUTH)
    assert response.json() == {"acked": 0}


@pytest.mark.parametrize("body", [b"{not json", b"[1,2]", b'{"ids": "1"}', b'{"ids": [1.5]}',
                                  b'{"ids": [true]}', b'{"nope": []}'])
def test_malformed_ack_is_400(client, body):
    response = client.post("/sync/ack", content=body, headers={**AUTH, "Content-Type": "application/json"})
    assert response.status_code == 400


def test_too_many_ids_is_400(client):
    response = client.post("/sync/ack", json={"ids": list(range(501))}, headers=AUTH)
    assert response.status_code == 400


def test_oversized_ack_body_is_413(client):
    response = client.post("/sync/ack", content=b'{"ids":[' + b"1," * 9000 + b"1]}",
                           headers={**AUTH, "Content-Type": "application/json"})
    assert response.status_code == 413


# ── Privacy of logs and responses ──

def test_responses_carry_message_text_only_on_pending(client, db, capsys):
    _insert(db, "in")
    client.get("/sync/pending", headers=AUTH)
    client.post("/sync/ack", json={"ids": [1]}, headers=AUTH)
    captured = capsys.readouterr()
    assert "hola" not in captured.out and "hola" not in captured.err
