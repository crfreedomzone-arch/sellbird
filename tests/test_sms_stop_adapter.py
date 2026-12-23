"""STOP from the HP queue: the source follows the key's provider, and the consumer is marked
do-not-contact. Temporary database with the real schema; nothing is sent."""

import asyncio
import sqlite3

import pytest

from sellbird.sms_stop_adapter import make_apply_stop, make_is_blocked
from sellbird.state import StateManager

PHONE = "+15550100401"


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "adapter.db")
    asyncio.run(StateManager(db_path=path).init_db())
    con = sqlite3.connect(path)
    # Minimal consumers table: the adapter reads only these columns here.
    con.execute("CREATE TABLE IF NOT EXISTS consumers (id TEXT PRIMARY KEY, full_name TEXT, phone TEXT, "
                "relation TEXT, interest_line TEXT, import_status TEXT, source_sheet TEXT, source_row INTEGER, "
                "import_batch_id TEXT, do_not_contact INTEGER DEFAULT 0, updated_at TEXT)")
    con.execute("INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
                "source_sheet, source_row, import_batch_id, do_not_contact) "
                "VALUES ('cons-a', 'Ficticia A', ?, 'x', 'aca', 'ok', 't.xlsx', 2, 'b', 0)", (PHONE,))
    con.execute("INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
                "source_sheet, source_row, import_batch_id, do_not_contact) "
                "VALUES ('cons-b', 'Ficticia B', '+15550100402', 'x', 'aca', 'ok', 't.xlsx', 3, 'b', 0)")
    con.commit()
    con.close()
    return path


def _row(path, phone=PHONE):
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT source, reason FROM phone_blocks WHERE phone = ?", (phone,)).fetchone()
    finally:
        con.close()


def _dnc(path, consumer_id):
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT do_not_contact FROM consumers WHERE id = ?", (consumer_id,)).fetchone()[0]
    finally:
        con.close()


def test_an_ez_key_records_the_ez_source(db):
    make_apply_stop(db)(PHONE, "a" * 64)          # EZ keys are bare SHA-256 hashes
    assert _row(db) == ("ez_texting_stop", "opted_out")


def test_a_telnyx_key_records_the_telnyx_source(db):
    make_apply_stop(db)(PHONE, "telnyx:6f1c2a3e-9b7d-4c5a-8e21-0a1b2c3d4e5f")
    assert _row(db) == ("telnyx_stop", "opted_out")


def test_the_matching_consumer_becomes_do_not_contact_and_others_do_not(db):
    make_apply_stop(db)(PHONE, "telnyx:stop-1")
    assert _dnc(db, "cons-a") == 1
    assert _dnc(db, "cons-b") == 0


def test_the_ez_path_now_marks_the_consumer_too(db):
    make_apply_stop(db)(PHONE, "b" * 64)
    assert _dnc(db, "cons-a") == 1


def test_a_repeated_stop_changes_nothing_and_does_not_fail(db):
    apply = make_apply_stop(db)
    apply(PHONE, "telnyx:stop-2")
    apply(PHONE, "telnyx:stop-3")
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (PHONE,)).fetchone()[0] == 1
    con.close()
    assert _dnc(db, "cons-a") == 1


def test_the_durable_gate_sees_the_block_after_apply(db):
    make_apply_stop(db)(PHONE, "telnyx:stop-4")
    assert make_is_blocked(db)(PHONE) is True


def test_an_unnormalisable_number_is_refused_and_nothing_is_written(db):
    with pytest.raises(ValueError):
        make_apply_stop(db)("not a phone", "telnyx:stop-5")
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM phone_blocks").fetchone()[0] == 0
    con.close()


def test_a_test_record_consumer_is_not_marked(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
                "source_sheet, source_row, import_batch_id, do_not_contact) "
                "VALUES ('cons-t', 'Prueba', '+15550100403', 'x', 'aca', 'test_record', 't.xlsx', 4, 'b', 0)")
    con.commit()
    con.close()
    make_apply_stop(db)("+15550100403", "telnyx:stop-6")
    assert _dnc(db, "cons-t") == 0
