"""The public EZ Texting route: signature gate, storage, size limit. Temporary database, no network."""

import base64
import hashlib
import hmac
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from sellbird import eztexting_webhook
from sellbird.eztexting_webhook import app

SECRET = "a-long-random-string"


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE consumers (id TEXT PRIMARY KEY, phone TEXT DEFAULT '',
          import_status TEXT DEFAULT 'active', do_not_contact INTEGER DEFAULT 0, updated_at TEXT DEFAULT '');
        CREATE TABLE phone_blocks (phone TEXT PRIMARY KEY, reason TEXT DEFAULT 'manual',
          source TEXT DEFAULT '', created_at TEXT);
        INSERT INTO consumers (id, phone) VALUES ('c1', '(972) 555-0100');
    """)
    con.commit()
    con.close()
    monkeypatch.setattr(eztexting_webhook, "_db_path", lambda: path)
    monkeypatch.setenv("EZTEXTING_WEBHOOK_SECRET", SECRET)
    return TestClient(app), path


def _sig(raw, secret=SECRET):
    return base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()


def _body(**fields):
    base = {"id": "1", "type": "inbound_text.received", "fromNumber": "19725550100",
            "toNumber": "18885550199", "message": "Hola", "received": "2026-12-20T10:00:00.000Z",
            "optIn": False, "optOut": False}
    base.update(fields)
    return json.dumps(base).encode()


def test_valid_callback_is_stored(client):
    c, path = client
    raw = _body()
    r = c.post("/webhooks/eztexting", content=raw, headers={"X-Signature-256": _sig(raw)})
    assert r.status_code == 204
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound WHERE consumer_id = 'c1'").fetchone()[0] == 1
    con.close()


def test_missing_or_wrong_signature_is_refused(client):
    c, path = client
    raw = _body()
    assert c.post("/webhooks/eztexting", content=raw).status_code == 401
    assert c.post("/webhooks/eztexting", content=raw, headers={"X-Signature-256": "bad"}).status_code == 401


def test_no_secret_configured_is_refused(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("EZTEXTING_WEBHOOK_SECRET", "")
    raw = _body()
    assert c.post("/webhooks/eztexting", content=raw, headers={"X-Signature-256": _sig(raw)}).status_code == 503


def test_repeated_callback_is_not_stored_twice(client):
    c, _ = client
    raw = _body()
    h = {"X-Signature-256": _sig(raw)}
    assert c.post("/webhooks/eztexting", content=raw, headers=h).status_code == 204
    assert c.post("/webhooks/eztexting", content=raw, headers=h).status_code == 200


def test_oversized_body_is_refused_before_reading_it(client):
    c, _ = client
    raw = b"x" * (eztexting_webhook.MAX_BODY_BYTES + 1)
    assert c.post("/webhooks/eztexting", content=raw, headers={"X-Signature-256": _sig(raw)}).status_code == 413


def test_other_routes_do_not_exist(client):
    c, _ = client
    assert c.get("/").status_code == 404
    assert c.get("/api/crm/leads").status_code == 404
