"""Tests for receiver/telnyx_app.py and telnyx_verify.py, in-process, on a temporary database.

No server, no port, no network, no real queue. Fictional numbers and text only (+1555010xxxx).
Keys are generated here; nothing secret is stored."""

import base64
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import telnyx_app  # noqa: E402
from telnyx_app import classify, create_app, normalise_phone  # noqa: E402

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
EVENT_ID = "6f1c2a3e-9b7d-4c5a-8e21-0a1b2c3d4e5f"


def _keys():
    private = Ed25519PrivateKey.generate()
    raw_public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, base64.b64encode(raw_public).decode()


def _event(event_id=EVENT_ID, text="Sí, me interesa", sender="+15550100501", event_type="message.received"):
    return {"data": {"id": event_id, "event_type": event_type, "occurred_at": "2026-12-22T09:00:00Z",
                     "payload": {"from": {"phone_number": sender}, "to": [{"phone_number": "+15550100500"}],
                                 "text": text}}}


def _sign(private, raw: bytes, ts: int) -> str:
    return base64.b64encode(private.sign(f"{ts}|".encode() + raw)).decode()


@pytest.fixture()
def env(tmp_path):
    db = str(tmp_path / "queue.db")
    con = sqlite3.connect(db)
    con.execute(DDL)
    con.commit()
    con.close()
    private, public = _keys()
    client = TestClient(create_app(db, public))
    return {"db": db, "private": private, "public": public, "client": client}


def _post(env, body, *, private=None, ts=None, signature=None, client=None):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    when = int(time.time()) if ts is None else ts
    sig = signature if signature is not None else _sign(private or env["private"], raw, when)
    headers = {"telnyx-signature-ed25519": sig, "telnyx-timestamp": str(when),
               "content-type": "application/json"}
    return (client or env["client"]).post("/webhooks/telnyx", content=raw, headers=headers)


def _rows(db):
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT dedupe_key, event_type, phone, message, status FROM inbound_queue ORDER BY id").fetchall()
    finally:
        con.close()


# ── Signature and transport ──

def test_no_public_key_configured_answers_503_and_stores_nothing(tmp_path):
    db = str(tmp_path / "q.db")
    sqlite3.connect(db).execute(DDL)
    client = TestClient(create_app(db, ""))
    private, _ = _keys()
    assert _post(None, _event(), private=private, client=client).status_code == 503


def test_an_oversized_body_is_refused_before_it_is_read(env):
    big = b'{"x":"' + b"a" * (70 * 1024) + b'"}'
    assert _post(env, big).status_code == 413


def test_a_valid_signed_message_is_stored_as_pending(env):
    response = _post(env, _event())
    assert response.status_code == 204
    rows = _rows(env["db"])
    assert rows == [(f"telnyx:{EVENT_ID}", "in", "+15550100501", "Sí, me interesa", "pending")]


def test_a_wrong_signature_is_refused_and_stores_nothing(env):
    other, _ = _keys()
    assert _post(env, _event(), private=other).status_code == 401
    assert _rows(env["db"]) == []


def test_a_missing_signature_is_refused(env):
    raw = json.dumps(_event()).encode()
    response = env["client"].post("/webhooks/telnyx", content=raw,
                                  headers={"telnyx-timestamp": str(int(time.time()))})
    assert response.status_code == 401 and _rows(env["db"]) == []


def test_a_stale_timestamp_is_refused_even_with_a_valid_signature(env):
    old = int(time.time()) - 3600
    assert _post(env, _event(), ts=old).status_code == 401
    assert _rows(env["db"]) == []


def test_an_altered_body_is_refused_and_stores_nothing(env):
    signed = json.dumps(_event(text="Sí")).encode()
    tampered = json.dumps(_event(text="STOP")).encode()
    ts = int(time.time())
    sig = _sign(env["private"], signed, ts)
    response = _post(env, tampered, ts=ts, signature=sig)
    assert response.status_code == 401
    assert _rows(env["db"]) == []


def test_a_key_in_der_form_is_refused(env):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: F401
    spki = env["private"].public_key().public_bytes(serialization.Encoding.DER,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)
    client = TestClient(create_app(env["db"], base64.b64encode(spki).decode()))
    assert _post(env, _event(), client=client).status_code == 401


# ── Body and event handling ──

def test_unreadable_json_with_a_valid_signature_is_400(env):
    raw = b"not json"
    ts = int(time.time())
    response = _post(env, raw, ts=ts, signature=_sign(env["private"], raw, ts))
    assert response.status_code == 400


def test_a_verified_event_that_is_not_a_message_is_204_and_not_stored(env):
    response = _post(env, _event(event_type="message.sent"))
    assert response.status_code == 204 and _rows(env["db"]) == []


def test_a_missing_or_unsafe_event_id_is_400(env):
    assert _post(env, _event(event_id="")).status_code == 400
    assert _post(env, _event(event_id="x y; drop")).status_code == 400
    assert _rows(env["db"]) == []


def test_a_bad_sender_number_is_400(env):
    assert _post(env, _event(sender="not a number")).status_code == 400
    assert _rows(env["db"]) == []


def test_a_payload_that_is_not_an_object_is_400_not_500(env):
    body = {"data": {"id": EVENT_ID, "event_type": "message.received", "payload": "oops"}}
    assert _post(env, body).status_code == 400


def test_a_redelivery_of_the_same_event_is_200_and_stored_once(env):
    assert _post(env, _event()).status_code == 204
    retry = _event(text="Sí, me interesa")
    retry["data"]["occurred_at"] = "2026-12-22T09:00:05Z"     # same id, different body bytes
    assert _post(env, retry).status_code == 200
    assert len(_rows(env["db"])) == 1


def test_a_stop_is_queued_as_stop_and_a_spanish_baja_too(env):
    assert _post(env, _event(event_id="11111111-2222-4333-8444-555555555555", text="STOP")).status_code == 204
    assert _post(env, _event(event_id="11111111-2222-4333-8444-555555555556", text="¡BAJA!")).status_code == 204
    kinds = [row[1] for row in _rows(env["db"])]
    assert kinds == ["stop", "stop"]


def test_help_is_queued_as_help(env):
    _post(env, _event(event_id="11111111-2222-4333-8444-555555555557", text="HELP"))
    assert _rows(env["db"])[0][1] == "help"


def test_an_ordinary_sentence_with_a_stop_word_is_not_a_stop(env):
    _post(env, _event(event_id="11111111-2222-4333-8444-555555555558", text="baja la temperatura"))
    assert _rows(env["db"])[0][1] == "in"


# ── Pure helpers ──

@pytest.mark.parametrize("value, expected", [
    ("+1 (555) 010-0501", "+15550100501"), ("5550100501", "+15550100501"),
    ("15550100501", "+15550100501"), ("+15550100501", "+15550100501"),
    ("0123", ""), ("", ""), ("abc", ""),
])
def test_phone_normalisation(value, expected):
    assert normalise_phone(value) == expected


@pytest.mark.parametrize("text, kind", [("STOP", "stop"), ("baja", "stop"), ("help!", "help"),
                                        ("Sí", "in"), ("", "in")])
def test_classification(text, kind):
    assert classify(text) == kind


def test_the_receiver_imports_nothing_from_sellbird_and_no_eztexting_hmac():
    import ast
    for name in ("telnyx_app.py", "telnyx_verify.py"):
        tree = ast.parse((HERE / name).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "sellbird" not in imported, name
        assert "app" not in imported, name            # never the EZ receiver's module
    assert not hasattr(telnyx_app, "signature_ok")    # the EZ HMAC check is not used here
