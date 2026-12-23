"""End to end: the real HP receiver app, the real sync client, the real gate and journal.

Everything runs in memory against temporary databases. No port is opened, no
network is used and nothing is sent. Fictional 555 numbers only."""

import asyncio
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

RECEIVER = Path(__file__).resolve().parent.parent / "receiver"
sys.path.insert(0, str(RECEIVER))

from fastapi.testclient import TestClient  # noqa: E402
from sync_server import create_app  # noqa: E402
from test_sync_server import DDL  # noqa: E402

from sellbird import consent as consent_mod  # noqa: E402
from sellbird.hp_sync_store import HpSyncStore  # noqa: E402
from sellbird.sms_gate import ALLOWED, SmsGate  # noqa: E402
from sellbird.sms_stop_adapter import make_apply_stop  # noqa: E402
from sellbird.state import StateManager  # noqa: E402
from sellbird.sync_client import HpSyncClient  # noqa: E402

TOKEN = "e2e-" + "t" * 40          # fictional, 45 characters
BASE = "http://100.78.65.35:8787"  # Tailscale range, the only address the client accepts
PHONE = "+15550100001"
NOW = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def receiver_db(tmp_path):
    path = str(tmp_path / "inbound_queue.db")
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.commit()
    con.close()
    return path


@pytest.fixture
def sellbird_db(tmp_path):
    path = str(tmp_path / "sellbird.db")
    asyncio.run(StateManager(db_path=path).init_db())
    return path


def _queue_stop(receiver_db, key="e2e-stop-001", phone=PHONE):
    con = sqlite3.connect(receiver_db)
    try:
        with con:
            cur = con.execute(
                "INSERT INTO inbound_queue (dedupe_key, event_type, phone, message, received, received_at, status) "
                "VALUES (?, 'stop', ?, 'STOP', '', '2026-12-21T17:59:00', 'pending')", (key, phone))
        return cur.lastrowid
    finally:
        con.close()


def _queue_status(receiver_db, row_id):
    con = sqlite3.connect(receiver_db)
    try:
        return con.execute("SELECT status FROM inbound_queue WHERE id = ?", (row_id,)).fetchone()[0]
    finally:
        con.close()


class _Unreachable(httpx.BaseTransport):
    def handle_request(self, request):
        raise httpx.ConnectError("HP is off", request=request)


def _client_to(receiver_db, transport=None):
    if transport is not None:
        return HpSyncClient(BASE, TOKEN, transport=transport)
    # The HP app in memory, through its own synchronous test client; the sync client's
    # address and token checks still run as in production.
    client = HpSyncClient(BASE, TOKEN)
    client._client = TestClient(create_app(receiver_db, TOKEN))
    return client


def test_a_stop_on_the_hp_is_applied_before_the_send_and_acked(receiver_db, sellbird_db):
    row = _queue_stop(receiver_db)
    journal = HpSyncStore(sellbird_db)
    gate = SmsGate(_client_to(receiver_db), make_apply_stop(sellbird_db, "1"), journal=journal)

    decision = gate.check(PHONE, NOW)

    assert decision.allowed is False and decision.code == "stop_received"
    assert _queue_status(receiver_db, row) == "processed"          # acked: the HP drops it
    assert asyncio.run(StateManager(db_path=sellbird_db).phone_blocked(PHONE))  # kept in Sellbird
    assert journal.last_success() == NOW
    assert [r for r in sqlite3.connect(sellbird_db).execute(
        "SELECT ok, stops_applied FROM hp_sync_log ORDER BY id")] == [(1, 1)]


def test_an_unreachable_hp_blocks_immediately_and_is_logged(receiver_db, sellbird_db):
    journal = HpSyncStore(sellbird_db)
    gate = SmsGate(_client_to(receiver_db, transport=_Unreachable()),
                   make_apply_stop(sellbird_db, "1"), journal=journal)

    decision = gate.check(PHONE, NOW)

    assert decision.allowed is False and decision.code == "hp_unavailable"
    assert journal.last_success() is None                          # never verified, so nothing is fresh
    assert sqlite3.connect(sellbird_db).execute(
        "SELECT ok, error FROM hp_sync_log").fetchall() == [(0, "sync_error")]


def test_a_clean_sync_allows_a_number_without_a_stop(receiver_db, sellbird_db):
    gate = SmsGate(_client_to(receiver_db), make_apply_stop(sellbird_db, "1"),
                   journal=HpSyncStore(sellbird_db))
    assert gate.check("+15550100009", NOW) == ALLOWED


def test_the_token_never_reaches_the_sellbird_database(receiver_db, sellbird_db):
    gate = SmsGate(_client_to(receiver_db, transport=_Unreachable()),
                   make_apply_stop(sellbird_db, "1"), journal=HpSyncStore(sellbird_db))
    gate.check(PHONE, NOW)
    con = sqlite3.connect(sellbird_db)
    try:
        dump = "\n".join(con.iterdump())
    finally:
        con.close()
    assert TOKEN not in dump


def test_a_restart_restores_the_last_verified_sync(receiver_db, sellbird_db):
    journal = HpSyncStore(sellbird_db)
    SmsGate(_client_to(receiver_db), make_apply_stop(sellbird_db, "1"), journal=journal).check(PHONE, NOW)
    restored = HpSyncStore(sellbird_db).last_success()
    assert restored == NOW
    # The restarted gate starts with that stamp, so a later stale check has something to compare.
    fresh = SmsGate(_client_to(receiver_db), make_apply_stop(sellbird_db, "1"),
                    journal=HpSyncStore(sellbird_db), last_success=restored)
    assert fresh.last_success == NOW
