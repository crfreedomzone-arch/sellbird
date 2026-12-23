"""Tests for the HP sync client, the STOP adapter, and their use inside SmsGate.

Uses httpx.MockTransport (no sockets) and a temporary SQLite file. The main
Sellbird database is never opened. Fictional numbers (+1555010xxxx)."""

import sqlite3

import httpx
import pytest

from sellbird.sms_gate import SmsGate, SyncError
from sellbird.sms_stop_adapter import make_apply_stop
from sellbird.sync_client import HpSyncClient

TOKEN = "t" * 40
BASE = "http://100.78.65.35:8787"
A = "+15550100001"
B = "+15550100002"

PHONE_BLOCKS_DDL = """
CREATE TABLE phone_blocks (phone TEXT PRIMARY KEY, reason TEXT DEFAULT 'manual',
  source TEXT DEFAULT '', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)
"""


def _client(handler):
    return HpSyncClient(BASE, TOKEN, transport=httpx.MockTransport(handler))


def _hp(rows=None, status_pending=200, status_ack=200, seen=None):
    seen = seen if seen is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.url.path == "/sync/pending":
            if status_pending != 200:
                return httpx.Response(status_pending)
            return httpx.Response(200, json=rows or [])
        if request.url.path == "/sync/ack":
            return httpx.Response(status_ack)
        return httpx.Response(404)

    return handler


# ── Client: construction safety ──

def test_refuses_a_public_address():
    with pytest.raises(ValueError):
        HpSyncClient("http://8.8.8.8:8787", TOKEN)


def test_refuses_a_lan_address():
    with pytest.raises(ValueError):
        HpSyncClient("http://192.168.1.217:8787", TOKEN)


def test_refuses_a_hostname_instead_of_an_ip():
    with pytest.raises(ValueError):
        HpSyncClient("http://crshomelab:8787", TOKEN)


def test_refuses_a_short_token():
    with pytest.raises(ValueError):
        HpSyncClient(BASE, "short")


def test_accepts_tailscale_address():
    HpSyncClient(BASE, TOKEN).close()


# ── Client: requests and token ──

def test_pending_sends_the_token_and_returns_rows():
    seen = []
    rows = [{"id": 1, "dedupe_key": "k1", "event_type": "stop", "phone": A}]
    client = _client(_hp(rows=rows, seen=seen))
    assert client.pending() == rows
    assert seen == [("GET", "/sync/pending", f"Bearer {TOKEN}")]


def test_refused_token_raises_sync_error():
    client = _client(_hp(status_pending=401))
    with pytest.raises(SyncError, match="refused"):
        client.pending()


def test_server_error_raises_sync_error():
    client = _client(_hp(status_pending=500))
    with pytest.raises(SyncError):
        client.pending()


def test_unreachable_hp_raises_sync_error():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(SyncError, match="could not reach"):
        _client(handler).pending()


def test_non_json_answer_raises_sync_error():
    def handler(request):
        return httpx.Response(200, text="<html>")

    with pytest.raises(SyncError, match="not JSON"):
        _client(handler).pending()


def test_ack_posts_ids_and_token():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("authorization"),
                     request.content))
        return httpx.Response(200)

    _client(handler).ack([7, 8])
    assert seen[0][0:3] == ("POST", "/sync/ack", f"Bearer {TOKEN}")
    assert b'"ids":[7,8]' in seen[0][3].replace(b" ", b"")


def test_ack_failure_raises_sync_error():
    with pytest.raises(SyncError):
        _client(_hp(status_ack=500)).ack([7])


def test_empty_ack_makes_no_request():
    seen = []
    _client(_hp(seen=seen)).ack([])
    assert seen == []


# ── STOP adapter ──

@pytest.fixture
def blocks_db(tmp_path):
    path = str(tmp_path / "blocks.db")
    con = sqlite3.connect(path)
    con.execute(PHONE_BLOCKS_DDL)
    con.commit()
    con.close()
    return path


def _blocks(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT phone, reason, source FROM phone_blocks ORDER BY phone").fetchall()
    finally:
        con.close()


def test_adapter_writes_an_opted_out_block(blocks_db):
    make_apply_stop(blocks_db)(A, "k7")
    assert _blocks(blocks_db) == [(A, "opted_out", "ez_texting_stop")]


def test_adapter_repeated_stop_changes_nothing(blocks_db):
    apply = make_apply_stop(blocks_db)
    apply(A, "k7")
    apply(A, "k7")
    apply(A, "k8")
    assert len(_blocks(blocks_db)) == 1


# ── Integration: client + gate + adapter, all local ──

def test_full_gate_blocks_a_stopped_number_and_records_it(blocks_db):
    rows = [{"id": 7, "dedupe_key": "k7", "event_type": "stop", "phone": A}]
    client = _client(_hp(rows=rows))
    gate = SmsGate(client, make_apply_stop(blocks_db))
    decision = gate.check(A)
    assert not decision.allowed and decision.code == "stop_received"
    assert _blocks(blocks_db) == [(A, "opted_out", "ez_texting_stop")]


def test_full_gate_hp_down_blocks_every_number(blocks_db):
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    gate = SmsGate(_client(handler), make_apply_stop(blocks_db))
    assert gate.check(B).code == "hp_unavailable"
    assert _blocks(blocks_db) == []


def test_full_gate_allows_when_hp_is_fine_and_no_stop(blocks_db):
    gate = SmsGate(_client(_hp(rows=[])), make_apply_stop(blocks_db))
    assert gate.check(B).allowed


# ── Review fixes: same normalisation as consent.check; a failed save holds and is not acked ──

def test_adapter_stores_the_same_key_consent_check_looks_up(blocks_db):
    make_apply_stop(blocks_db)("+1 (555) 010-0001", "k9")
    assert _blocks(blocks_db) == [(A, "opted_out", "ez_texting_stop")]


def test_adapter_refuses_a_number_it_cannot_normalise(blocks_db):
    with pytest.raises(ValueError):
        make_apply_stop(blocks_db)("not-a-phone", "k10")
    assert _blocks(blocks_db) == []


def test_failed_save_holds_everything_and_does_not_ack(blocks_db):
    seen = []
    rows = [{"id": 11, "dedupe_key": "k11", "event_type": "stop", "phone": A}]

    def broken_apply(phone, key):
        raise sqlite3.OperationalError("database is locked")

    gate = SmsGate(_client(_hp(rows=rows, seen=seen)), broken_apply)
    decision = gate.check(B)
    assert not decision.allowed and decision.code == "hp_unavailable"
    assert ("POST", "/sync/ack", f"Bearer {TOKEN}") not in seen


def test_failed_save_is_applied_and_acked_on_the_next_check(blocks_db):
    seen = []
    rows = [{"id": 12, "dedupe_key": "k12", "event_type": "stop", "phone": A}]
    calls = {"n": 0}
    real = make_apply_stop(blocks_db)

    def flaky_apply(phone, key):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        real(phone, key)

    gate = SmsGate(_client(_hp(rows=rows, seen=seen)), flaky_apply)
    assert gate.check(A).code == "hp_unavailable"
    decision = gate.check(A)
    assert decision.code == "stop_received"
    assert _blocks(blocks_db) == [(A, "opted_out", "ez_texting_stop")]
    assert ("POST", "/sync/ack", f"Bearer {TOKEN}") in seen
