"""The HP sync journal: last successful sync and attempts, in a temporary database.

Fake sync source only. Nothing is sent and no real database is opened."""

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

from sellbird.hp_sync_store import ERROR_CATEGORY, HpSyncStore
from sellbird.sms_gate import ALLOWED, SmsGate, SyncError
from sellbird.state import StateManager

T0 = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)


def _db(tmp_path):
    db = str(tmp_path / "journal.db")
    asyncio.run(StateManager(db_path=db).init_db())
    return db


class _Source:
    def __init__(self, rows=None, fail=False, secret="tok_SECRET_VALUE"):
        self.rows = rows or []
        self.fail = fail
        self.secret = secret
        self.acked = []

    def pending(self):
        if self.fail:
            raise SyncError(f"HP refused {self.secret}")
        return list(self.rows)

    def ack(self, ids):
        self.acked.extend(ids)


class _BrokenJournal:
    def record(self, **kwargs):
        raise sqlite3.OperationalError("disk full")


def _stop(row_id, phone, key):
    return {"id": row_id, "dedupe_key": key, "event_type": "stop", "phone": phone}


def _rows(db, sql, args=()):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_a_successful_sync_is_recorded_and_restored(tmp_path):
    db = _db(tmp_path)
    journal = HpSyncStore(db)
    gate = SmsGate(_Source(), lambda p, k: None, journal=journal)
    gate.refresh(T0)
    assert journal.last_success() == T0
    assert _rows(db, "SELECT ok, stops_applied FROM hp_sync_log") == [(1, 0)]
    # A new process restores the stamp instead of starting from nothing.
    restored = HpSyncStore(db).last_success()
    assert restored == T0 and restored.tzinfo is not None


def test_a_failed_sync_is_logged_and_does_not_move_last_success(tmp_path):
    db = _db(tmp_path)
    journal = HpSyncStore(db)
    gate = SmsGate(_Source(), lambda p, k: None, journal=journal)
    gate.refresh(T0)
    failing = SmsGate(_Source(fail=True), lambda p, k: None, journal=journal, last_success=T0)
    try:
        failing.refresh(T0 + timedelta(minutes=5))
    except SyncError:
        pass
    assert journal.last_success() == T0            # unchanged by the failure
    assert _rows(db, "SELECT ok FROM hp_sync_log ORDER BY id") == [(1,), (0,)]


def test_the_journal_never_stores_the_raw_error_or_a_token(tmp_path):
    db = _db(tmp_path)
    failing = SmsGate(_Source(fail=True, secret="tok_SECRET_VALUE"), lambda p, k: None,
                      journal=HpSyncStore(db))
    try:
        failing.refresh(T0)
    except SyncError:
        pass
    error_values = [r[0] for r in _rows(db, "SELECT error FROM hp_sync_log")]
    assert error_values == [ERROR_CATEGORY]
    con = sqlite3.connect(db)
    try:
        dump = "\n".join(con.iterdump())
    finally:
        con.close()
    assert "tok_SECRET_VALUE" not in dump


def test_a_journal_that_cannot_write_does_not_change_the_decision(tmp_path):
    gate = SmsGate(_Source(), lambda p, k: None, journal=_BrokenJournal())
    assert gate.check("+15550100001", T0) == ALLOWED


def test_a_repeated_stop_is_applied_once_and_counted_once(tmp_path):
    db = _db(tmp_path)
    applied = []
    source = _Source(rows=[_stop(7, "+15550100002", "k-7")])
    gate = SmsGate(source, lambda p, k: applied.append(k), journal=HpSyncStore(db))
    gate.refresh(T0)
    gate.refresh(T0 + timedelta(minutes=1))
    assert applied == ["k-7"]
    assert [r[0] for r in _rows(db, "SELECT stops_applied FROM hp_sync_log ORDER BY id")] == [1, 0]


def test_no_journal_means_the_gate_works_as_before():
    gate = SmsGate(_Source(), lambda p, k: None)
    gate.refresh(T0)
    assert gate.last_success == T0


# ── The gate reads the durable block list (survives a restart with an empty HP queue) ──

from sellbird.sms_stop_adapter import make_apply_stop, make_is_blocked  # noqa: E402


class _EmptyHp:
    def pending(self):
        return []

    def ack(self, ids):
        raise AssertionError("nothing to ack")


def test_a_restarted_gate_with_an_empty_hp_still_blocks_a_recorded_stop(tmp_path):
    db = _db(tmp_path)
    make_apply_stop(db, "1")("+15550100001", "k-1")          # the STOP was recorded earlier
    gate = SmsGate(_EmptyHp(), make_apply_stop(db, "1"), is_blocked=make_is_blocked(db, "1"))
    decision = gate.check("+15550100001", T0)
    assert decision.allowed is False and decision.code == "stop_received"


def test_a_number_without_a_recorded_stop_is_still_allowed(tmp_path):
    db = _db(tmp_path)
    make_apply_stop(db, "1")("+15550100001", "k-1")
    gate = SmsGate(_EmptyHp(), make_apply_stop(db, "1"), is_blocked=make_is_blocked(db, "1"))
    assert gate.check("+15550100009", T0) == ALLOWED


def test_an_unreadable_block_list_fails_closed_without_pausing_the_campaign(tmp_path):
    def broken(phone):
        raise sqlite3.OperationalError("disk I/O error")
    gate = SmsGate(_EmptyHp(), lambda p, k: None, is_blocked=broken)
    decision = gate.check("+15550100009", T0)
    assert decision.allowed is False and decision.code == "stop_check_failed"
