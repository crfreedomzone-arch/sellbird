"""Final targeted checks for HP sync: durable STOP, HP down, and a last sync older than 15 minutes.

Everything runs in memory against temporary databases: the real receiver app, the real sync
client, the real gate and the real journal. No port, no network, no SMS, no provider.
Fictional 555 numbers only."""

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

from sellbird.hp_sync_store import HpSyncStore  # noqa: E402
from sellbird.sms_gate import MAX_SYNC_AGE, SmsGate  # noqa: E402
from sellbird.sms_stop_adapter import make_apply_stop, make_is_blocked  # noqa: E402
from sellbird.state import StateManager  # noqa: E402
from sellbird.sync_client import HpSyncClient  # noqa: E402

TOKEN = "final-" + "t" * 40
BASE = "http://100.78.65.35:8787"
FAKE = "+15550100001"
NOW = datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)


@pytest.fixture
def hp_db(tmp_path):
    path = str(tmp_path / "inbound_queue.db")
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.commit()
    con.close()
    return path


@pytest.fixture
def sb_db(tmp_path):
    path = str(tmp_path / "sellbird.db")
    asyncio.run(StateManager(db_path=path).init_db())
    return path


def _hp_client(hp_db):
    client = HpSyncClient(BASE, TOKEN)
    client._client = TestClient(create_app(hp_db, TOKEN))
    return client


def _queue_stop(hp_db, key):
    con = sqlite3.connect(hp_db)
    try:
        with con:
            cur = con.execute(
                "INSERT INTO inbound_queue (dedupe_key, event_type, phone, message, received, received_at, status) "
                "VALUES (?, 'stop', ?, 'STOP', '', '2026-12-21T18:59:00', 'pending')", (key, FAKE))
        return cur.lastrowid
    finally:
        con.close()


def _count(db, sql, args=()):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchone()[0]
    finally:
        con.close()


class _Unreachable(httpx.BaseTransport):
    def handle_request(self, request):
        raise httpx.ConnectError("HP is off", request=request)


# ── 1. STOP durable ──

def test_stop_is_synced_blocked_acked_and_stays_blocked_after_the_queue_is_empty(hp_db, sb_db):
    row = _queue_stop(hp_db, "final-stop-1")
    gate = SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"), journal=HpSyncStore(sb_db),
                   is_blocked=make_is_blocked(sb_db, "1"))
    first = gate.check(FAKE, NOW)

    assert first.allowed is False and first.code == "stop_received"
    assert _count(hp_db, "SELECT COUNT(*) FROM inbound_queue WHERE id = ? AND status = 'processed'", (row,)) == 1
    assert _count(hp_db, "SELECT COUNT(*) FROM inbound_queue WHERE status = 'pending'") == 0
    assert _count(sb_db, "SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (FAKE,)) == 1


def test_a_new_gate_with_an_empty_queue_still_blocks_the_number(hp_db, sb_db):
    _queue_stop(hp_db, "final-stop-2")
    SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"), is_blocked=make_is_blocked(sb_db, "1")).check(FAKE, NOW)

    restarted = SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"), journal=HpSyncStore(sb_db),
                        is_blocked=make_is_blocked(sb_db, "1"))
    decision = restarted.check(FAKE, NOW + timedelta(minutes=1))

    assert decision.allowed is False and decision.code == "stop_received"


def test_syncing_again_does_not_duplicate_the_block(hp_db, sb_db):
    _queue_stop(hp_db, "final-stop-3")
    for minutes in (0, 1, 2):
        SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"), journal=HpSyncStore(sb_db),
                is_blocked=make_is_blocked(sb_db, "1")).check(FAKE, NOW + timedelta(minutes=minutes))

    assert _count(sb_db, "SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (FAKE,)) == 1
    assert _count(hp_db, "SELECT COUNT(*) FROM inbound_queue WHERE status = 'pending'") == 0


def test_a_lost_ack_makes_the_hp_resend_the_stop_and_the_block_is_not_duplicated(hp_db, sb_db):
    # First sync applies and acks the STOP. Then the ack is "lost": the HP row is pending again.
    row = _queue_stop(hp_db, "final-stop-4")
    SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"), is_blocked=make_is_blocked(sb_db, "1")).check(FAKE, NOW)
    con = sqlite3.connect(hp_db)
    with con:
        con.execute("UPDATE inbound_queue SET status = 'pending' WHERE id = ?", (row,))
    con.close()

    decision = SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"),
                       is_blocked=make_is_blocked(sb_db, "1")).check(FAKE, NOW + timedelta(minutes=1))

    assert decision.allowed is False
    assert _count(sb_db, "SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (FAKE,)) == 1


# ── 2. HP down: the send is blocked and the provider is never called ──

def test_hp_down_blocks_the_gate_decision(sb_db):
    # The provider call is verified where it happens: texting.send_approved and campaigns.send_approved
    # only call the provider after the gate allows (tests: test_an_unreachable_hp_holds_the_text_and_sends_nothing,
    # test_campaign_with_hp_unreachable_pauses_in_waiting_hp_and_sends_nothing).
    gate = SmsGate(_hp_client_unreachable(), make_apply_stop(sb_db, "1"), is_blocked=make_is_blocked(sb_db, "1"))
    decision = gate.check("+15550100009", NOW)

    assert decision.allowed is False and decision.code == "hp_unavailable"


def _hp_client_unreachable():
    return HpSyncClient(BASE, TOKEN, transport=_Unreachable())


# ── 3. Last successful sync older than 15 minutes ──

def test_an_old_last_sync_with_the_hp_down_blocks_the_send(hp_db, sb_db):
    old = NOW - MAX_SYNC_AGE - timedelta(minutes=1)
    gate = SmsGate(_hp_client_unreachable(), make_apply_stop(sb_db, "1"),
                   last_success=old, is_blocked=make_is_blocked(sb_db, "1"))
    decision = gate.check("+15550100009", NOW)

    assert decision.allowed is False and decision.code == "hp_unavailable"
    assert gate.last_success == old                       # a failed sync does not refresh the stamp


def test_an_old_last_sync_with_the_hp_answering_is_refreshed_and_allowed(hp_db, sb_db):
    # Documented behaviour: every check asks the HP first. A live answer is a fresh sync,
    # so the old stamp does not block by itself. The 15-minute branch is therefore a guard
    # that the normal path never reaches while the HP answers.
    old = NOW - MAX_SYNC_AGE - timedelta(minutes=1)
    gate = SmsGate(_hp_client(hp_db), make_apply_stop(sb_db, "1"),
                   last_success=old, is_blocked=make_is_blocked(sb_db, "1"))
    decision = gate.check("+15550100009", NOW)

    assert decision.allowed is True
    assert gate.last_success == NOW
