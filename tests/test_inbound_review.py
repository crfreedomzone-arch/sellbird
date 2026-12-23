"""The read-only review of inbound texts kept as "review". Temporary databases, no network.
Fictional numbers only (+1555010xxxx and a deliberately unrecognisable value)."""

import argparse
import asyncio
import hashlib
import sqlite3
from types import SimpleNamespace

import pytest

from sellbird import inbound_review
from sellbird.state import StateManager


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def _add(sm, *, status, direction="in", phone="+15550100701", body="hola", sid="SM1",
         created="2026-12-22T10:00:00", error=""):
    text_id = run(sm.add_text(phone=phone, direction=direction, body=body, status=status,
                              provider_sid=sid, created_at=created))
    if error:
        run(sm.update_text(text_id, error=error))
    return text_id


BAD = "not-a-phone-555"
REASON = "unrecognised number: needs a human decision"
STOP_REASON = "possible STOP: unrecognised number, needs a human decision"


def test_lists_only_inbound_texts_in_review(db):
    kept = _add(db, status="review", phone=BAD, sid="SMr1", created="2026-12-22T10:00:00", error=REASON)
    _add(db, status="received", phone="+15550100702", sid="SMr2")                       # normal inbound
    _add(db, status="sent", direction="out", phone="+15550100703", sid="SMr3")          # outbound
    _add(db, status="approved", direction="out", phone="+15550100704", sid="SMr4")      # waiting to send
    rows = inbound_review.list_review(db.db_path)
    assert [r["id"] for r in rows] == [kept]
    assert rows[0]["phone"] == BAD and rows[0]["provider_sid"] == "SMr1"
    assert rows[0]["reason"] == REASON and rows[0]["possible_stop"] is False


def test_an_empty_queue_says_so(db):
    assert inbound_review.list_review(db.db_path) == []
    assert "No inbound texts waiting" in inbound_review.format_rows([])


def test_possible_stops_are_filtered_and_labelled_as_not_blocks(db):
    _add(db, status="review", phone=BAD, sid="SMa1", error=REASON, body="Me interesa")
    stop = _add(db, status="review", phone=BAD, sid="SMa2", error=STOP_REASON, body="BAJA")
    rows = inbound_review.list_review(db.db_path, only_possible_stop=True)
    assert [r["id"] for r in rows] == [stop]
    assert rows[0]["possible_stop"] is True
    text = inbound_review.format_rows(rows)
    assert "POSSIBLE STOP (not a block)" in text
    assert "NOT a block" in text


def test_filters_by_day_inclusive(db):
    _add(db, status="review", phone=BAD, sid="SMd1", error=REASON, created="2026-12-20T23:59:00")
    mid = _add(db, status="review", phone=BAD, sid="SMd2", error=REASON, created="2026-12-21T08:00:00")
    _add(db, status="review", phone=BAD, sid="SMd3", error=REASON, created="2026-12-23T00:00:01")
    assert [r["id"] for r in inbound_review.list_review(db.db_path, since="2026-12-21", until="2026-12-21")] == [mid]
    assert len(inbound_review.list_review(db.db_path, since="2026-12-21")) == 2
    assert len(inbound_review.list_review(db.db_path, until="2026-12-21")) == 2


def test_the_listing_does_not_change_the_database(db):
    _add(db, status="review", phone=BAD, sid="SMn1", error=STOP_REASON, body="BAJA")
    _add(db, status="received", phone="+15550100705", sid="SMn2")
    before = hashlib.sha256(open(db.db_path, "rb").read()).hexdigest()
    inbound_review.list_review(db.db_path)
    inbound_review.list_review(db.db_path, only_possible_stop=True, since="2026-12-01", until="2026-12-31")
    after = hashlib.sha256(open(db.db_path, "rb").read()).hexdigest()
    assert before == after


def test_the_connection_refuses_any_write(db):
    con = inbound_review._read_only(db.db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE texts SET status = 'approved'")
    finally:
        con.close()


def test_the_listing_shows_no_name_or_company(db):
    _add(db, status="review", phone=BAD, sid="SMp1", error=REASON)
    row = inbound_review.list_review(db.db_path)[0]
    assert set(row) == {"id", "received", "phone", "provider_sid", "body", "reason", "possible_stop"}


def test_the_cli_command_passes_filters_and_prints_the_warning(db, monkeypatch, capsys):
    import sellbird.state as state_module
    from sellbird import cli

    _add(db, status="review", phone=BAD, sid="SMc1", error=STOP_REASON, body="BAJA")
    monkeypatch.setattr(state_module, "StateManager", lambda *a, **k: SimpleNamespace(db_path=db.db_path))
    args = argparse.Namespace(since="", until="", stop=True, limit=10)
    cli.cmd_review_texts(args)
    out = capsys.readouterr().out
    assert "SMc1" in out and "POSSIBLE STOP (not a block)" in out and "NOT a block" in out
