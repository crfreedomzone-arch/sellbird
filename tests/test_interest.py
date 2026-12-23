"""Replies to commercial SMS: classification, prospects, duplicates, STOP, ambiguity, call requests.

Temporary database, fictional 555 numbers. Nothing is sent and no provider is contacted."""

import sqlite3

import pytest

from sellbird import interest
from sellbird.eztexting import INBOUND_TABLE
from sellbird.state import StateManager

PHONE = "+15550100001"
OTHER = "+15550100002"


# ── Classification (pure) ──

@pytest.mark.parametrize("text, expected", [
    ("Sí", "INTERESADO"),
    ("sí, me interesa el de Medicare", "INTERESADO"),
    ("Estoy interesado, quiero info", "INTERESADO"),
    ("¿Cuánto cuesta?", "INTERESADO_POR_CONFIRMAR"),
    ("cuanto es el precio?", "INTERESADO_POR_CONFIRMAR"),
    ("No gracias", "NO_INTERESADO"),
    ("no me interesa, no me llames", "NO_INTERESADO"),
    ("ok", "REVISION_MANUAL"),                 # ambiguous: never interest
    ("sí no sé", "REVISION_MANUAL"),           # both signals: a person decides
    ("", "REVISION_MANUAL"),
    ("zzz qwerty", "REVISION_MANUAL"),
])
def test_classification(text, expected):
    assert interest.classify(text)["classification"] == expected


def test_a_call_request_is_recorded_but_is_not_a_yes_to_every_question():
    d = interest.classify("llámame")
    assert d["call_requested"] is True
    assert d["classification"] == "INTERESADO_POR_CONFIRMAR"


def test_no_call_request_is_recorded_when_the_person_says_not_to_call():
    d = interest.classify("no me llames")
    assert d["call_requested"] is False


def test_the_line_is_detected_and_both_lines_named_stay_unknown():
    assert interest.classify("sí, me interesa Medicare")["line"] == "medicare"
    assert interest.classify("sí, el seguro de salud")["line"] == "aca"
    assert interest.classify("sí, de ACA o de Medicare")["line"] == "unknown"


def test_interest_alone_does_not_mean_a_call_was_authorised():
    d = interest.classify("sí, me interesa")
    assert d["classification"] == "INTERESADO" and d["call_requested"] is False


# ── Database: prospects, duplicates, STOP, tracking ──

@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "interest.db")
    import asyncio
    asyncio.run(StateManager(db_path=path).init_db())
    con = sqlite3.connect(path)
    con.execute(INBOUND_TABLE)
    con.execute("INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
                "source_sheet, source_row, import_batch_id, do_not_contact) "
                "VALUES ('c1', 'Persona Ficticia', ?, 'x', 'medicare', 'ok', 'test.xlsx', 2, 'b', 0)", (PHONE,))
    con.commit()
    con.close()
    return path


def _inbound(path, key, phone, body, kind="in", at="2026-12-21T10:00:00"):
    con = sqlite3.connect(path)
    with con:
        con.execute(INBOUND_TABLE)
        con.execute("INSERT INTO ez_inbound (dedupe_key, kind, phone, consumer_id, body, received, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (key, kind, phone, "c1" if phone == PHONE else "", body, "", at))
    con.close()


def test_an_interested_reply_creates_one_prospect_with_name_line_and_original_message(db):
    _inbound(db, "k1", PHONE, "Sí, me interesa Medicare", at="2026-12-21T10:00:00")
    result = interest.process_inbound(db)
    rows = interest.list_prospects(db)
    assert result["new_prospects"] == 1 and len(rows) == 1
    row = rows[0]
    assert row["full_name"] == "Persona Ficticia" and row["line"] == "medicare"
    assert row["original_message"] == "Sí, me interesa Medicare"
    assert row["first_received"] == "2026-12-21T10:00:00"
    assert row["tracking_status"] == "PENDIENTE_DE_LLAMADA"
    assert row["call_requested"] == 0


def test_processing_twice_does_not_duplicate_anything(db):
    _inbound(db, "k1", PHONE, "Sí")
    interest.process_inbound(db)
    again = interest.process_inbound(db)
    assert again["seen"] == 0 and len(interest.list_prospects(db)) == 1


def test_repeated_replies_from_one_phone_are_one_prospect_with_the_call_request_kept(db):
    _inbound(db, "k1", PHONE, "Sí, me interesa", at="2026-12-21T10:00:00")
    _inbound(db, "k2", PHONE, "llámame por favor", at="2026-12-21T11:00:00")
    interest.process_inbound(db)
    rows = interest.list_prospects(db)
    assert len(rows) == 1
    assert rows[0]["call_requested"] == 1
    assert rows[0]["first_received"] == "2026-12-21T10:00:00"


def test_an_ambiguous_reply_creates_no_prospect_and_is_not_authorisation(db):
    _inbound(db, "k1", PHONE, "ok")
    result = interest.process_inbound(db)
    assert result["new_prospects"] == 0 and result["not_prospects"] == 1
    assert interest.list_prospects(db) == []


def test_stop_and_help_rows_never_become_prospects(db):
    _inbound(db, "k1", PHONE, "STOP", kind="stop")
    _inbound(db, "k2", PHONE, "HELP", kind="help")
    interest.process_inbound(db)
    assert interest.list_prospects(db) == []


def test_a_no_reply_is_not_a_prospect(db):
    _inbound(db, "k1", PHONE, "No gracias")
    interest.process_inbound(db)
    assert interest.list_prospects(db) == []


def test_tracking_moves_along_and_a_person_must_say_who(db):
    _inbound(db, "k1", PHONE, "Sí")
    interest.process_inbound(db)
    pid = interest.list_prospects(db)[0]["id"]
    interest.set_tracking(db, pid, "LLAMADO", by="Ana")
    assert interest.list_prospects(db, tracking="LLAMADO")[0]["id"] == pid
    with pytest.raises(ValueError):
        interest.set_tracking(db, pid, "LLAMADO", by="   ")
    with pytest.raises(ValueError):
        interest.set_tracking(db, pid, "VENDIDO", by="Ana")


def test_a_second_phone_is_a_second_prospect_and_lines_stay_separate(db):
    _inbound(db, "k1", PHONE, "Sí, Medicare")
    _inbound(db, "k2", OTHER, "Sí, el seguro de salud")
    interest.process_inbound(db)
    lines = {r["phone"]: r["line"] for r in interest.list_prospects(db)}
    assert lines == {PHONE: "medicare", OTHER: "aca"}


def test_llameme_is_a_call_request():
    assert interest.classify("Sí, llámeme por favor")["call_requested"] is True
