"""Tests for receiver/app.py using an in-process client and a temporary database.

No server is started, no port is opened, and the real queue is never touched.
Fictional numbers and text only (+1555010xxxx)."""

import base64
import hashlib
import hmac
import json
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

from app import create_app, normalise_phone  # noqa: E402

SECRET = "a-long-random-string"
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


def _sign(body: bytes, secret: str = SECRET) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def _body(**overrides) -> bytes:
    data = {"id": "128461504003", "type": "inbound_text.received", "fromNumber": "+15551234567",
            "toNumber": "18885550199", "message": "Thanks, got it!",
            "received": "2026-11-05T18:26:42.117Z", "optIn": False, "optOut": False}
    data.update(overrides)
    return json.dumps(data, separators=(",", ":")).encode()


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "queue.db")
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.commit()
    con.close()
    return path


@pytest.fixture
def client(db):
    return TestClient(create_app(db, SECRET))


def _post(client, body: bytes, signature: str | None = None):
    headers = {"X-Signature-256": _sign(body) if signature is None else signature,
               "Content-Type": "application/json"}
    return client.post("/webhooks/eztexting", content=body, headers=headers)


def _rows(db):
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT event_type, phone, message, status FROM inbound_queue ORDER BY id").fetchall()
    finally:
        con.close()


def test_valid_text_is_stored_and_answers_204(client, db):
    response = _post(client, _body())
    assert response.status_code == 204
    assert _rows(db) == [("in", "+15551234567", "Thanks, got it!", "pending")]


def test_identical_redelivery_answers_200_and_is_not_stored_twice(client, db):
    body = _body()
    assert _post(client, body).status_code == 204
    assert _post(client, body).status_code == 200
    assert len(_rows(db)) == 1


def test_stop_is_classified_and_stored(client, db):
    assert _post(client, _body(message="STOP")).status_code == 204
    assert _rows(db)[0][0] == "stop"


def test_stop_phrase_with_other_words_is_not_a_stop(client, db):
    assert _post(client, _body(message="Stop by our office")).status_code == 204
    assert _rows(db)[0][0] == "in"


def test_help_is_classified_and_stored(client, db):
    assert _post(client, _body(message="HELP")).status_code == 204
    assert _rows(db)[0][0] == "help"


def test_opt_in_event_is_classified(client, db):
    body = json.dumps({"type": "keyword.opt_in", "fromNumber": "+15551234567",
                       "keyword": "JOIN", "received": "2026-11-05T19:04:37.902+00:00"},
                      separators=(",", ":")).encode()
    assert _post(client, body).status_code == 204
    assert _rows(db)[0][0] == "opt_in"


def test_unhandled_event_type_is_acknowledged_and_not_stored(client, db):
    body = _body(type="contact.created")
    assert _post(client, body).status_code == 204
    assert _rows(db) == []


def test_bad_signature_answers_401_and_stores_nothing(client, db):
    assert _post(client, _body(), signature="AAAA").status_code == 401
    assert _post(client, _body(), signature="").status_code == 401
    assert _rows(db) == []


def test_changed_body_fails_the_signature(client, db):
    good = _body()
    signature = _sign(good)
    headers = {"X-Signature-256": signature}
    assert client.post("/webhooks/eztexting", content=good + b" ", headers=headers).status_code == 401
    assert _rows(db) == []


def test_missing_secret_answers_503(db):
    client = TestClient(create_app(db, ""))
    assert _post(client, _body(), signature="x").status_code == 503


def test_unreadable_json_answers_400(client, db):
    body = b"{not json"
    assert _post(client, body).status_code == 400
    assert _rows(db) == []


def test_non_object_json_answers_400(client):
    body = b"[1, 2, 3]"
    assert _post(client, body).status_code == 400


def test_missing_or_invalid_phone_answers_400(client, db):
    assert _post(client, _body(fromNumber="")).status_code == 400
    assert _post(client, _body(fromNumber="call me")).status_code == 400
    assert _rows(db) == []


def test_body_over_limit_answers_413_without_storing(client, db):
    body = _body(message="x" * (64 * 1024 + 10))
    assert _post(client, body).status_code == 413
    assert _rows(db) == []


def test_phone_normalisation():
    assert normalise_phone("+15551234567") == "+15551234567"
    assert normalise_phone("(555) 123-4567") == "+15551234567"
    assert normalise_phone("1-555-123-4567") == "+15551234567"
    assert normalise_phone("+44 20 7946 0958") == "+442079460958"
    assert normalise_phone("555-1234") == ""
    assert normalise_phone("") == ""


def test_no_sellbird_import_in_receiver_files():
    import ast

    for name in ("app.py", "dedupe_store.py", "stop.py"):
        tree = ast.parse((HERE / name).read_text(encoding="utf-8"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        assert not any(m.split(".")[0] == "sellbird" for m in modules), (name, modules)
