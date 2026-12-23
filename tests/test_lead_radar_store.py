"""Lead Radar's storage: recording replies, the call list, and call outcomes.

Fictional data only (555 numbers, example.com). Nothing is sent or dialled."""

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from sellbird import lead_radar as lr
from sellbird.state import StateManager

PHONE = "+13035550119"
OTHER = "+13035550123"
NOW = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def _record(state, body, *, phone=PHONE, key=None, minutes_ago=0):
    # Relative to the real clock, because the metrics measure waiting time against it.
    received = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    return run(lr.record_reply(state, phone=phone, body=body, received_at=received,
                               dedup_key=key or f"{phone}|{body}|{received}", country="1"))


def test_the_migration_creates_the_table(state):
    with sqlite3.connect(state.db_path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "radar_leads" in names


def test_explicit_interest_is_stored_and_listed_first(state):
    result = _record(state, "Llámame, por favor", minutes_ago=5)
    assert result["status"] == "new"
    assert result["priority"] == lr.VERY_INTERESTED
    queue = run(lr.call_list(state))
    assert [r["id"] for r in queue] == [result["id"]]


def test_the_same_reply_is_recorded_once(state):
    first = _record(state, "Quiero información", key="sid-1")
    second = _record(state, "Quiero información", key="sid-1")
    assert first["status"] == "new"
    assert second["status"] == "duplicate"
    assert len(run(state.radar_list())) == 1


def test_a_blocked_number_is_kept_as_evidence_but_never_called(state):
    run(state.block_phone(PHONE, reason="opted_out", source="test"))
    result = _record(state, "Quiero inscribirme")
    assert result["status"] == "blocked"
    assert run(lr.call_list(state)) == []
    row = run(state.radar_list())[0]
    assert row["message"] == "Quiero inscribirme"
    assert "blocked" in row["reason"]


def test_an_opt_out_reply_blocks_the_number_and_is_never_on_the_call_list(state):
    result = _record(state, "STOP")
    assert result["status"] == "blocked"
    assert run(state.phone_blocked(PHONE)) == "opted_out"
    assert run(lr.call_list(state)) == []


def test_a_stop_does_not_leave_an_older_interest_on_the_call_list(state):
    _record(state, "Quiero inscribirme", key="old", minutes_ago=30)
    _record(state, "STOP", key="new")
    assert run(lr.call_list(state)) == []


def test_needs_information_goes_to_follow_up_not_the_call_list(state):
    result = _record(state, "Tengo algunas preguntas")
    assert result["status"] == "follow_up"
    assert run(lr.call_list(state)) == []


def test_uncertain_replies_go_to_manual_review_and_are_not_assumed_interest(state):
    result = _record(state, "ok gracias")
    assert result["status"] == "manual_review"
    assert run(lr.call_list(state)) == []


def test_the_call_list_orders_urgent_first_then_the_longest_wait(state):
    _record(state, "¿Qué planes ofrecen?", phone=OTHER, minutes_ago=600)
    _record(state, "Quiero inscribirme", minutes_ago=5)
    _record(state, "Me interesa el seguro", minutes_ago=300)
    queue = run(lr.call_list(state))
    labels = [r["priority"] for r in queue]
    assert labels == sorted(labels)
    assert labels[0] == lr.VERY_INTERESTED
    very = [r for r in queue if r["priority"] == lr.VERY_INTERESTED]
    assert very[0]["received_at"] < very[1]["received_at"]   # the older request waited longer


def test_a_call_outcome_takes_the_person_off_the_list(state):
    result = _record(state, "Quiero información")
    assert run(state.radar_set_outcome(result["id"], status="called_answered", notes="asked for a quote"))
    assert run(lr.call_list(state)) == []
    row = run(state.radar_list())[0]
    assert row["status"] == "called_answered"
    assert row["notes"] == "asked for a quote"
    assert row["last_contact_at"]


def test_an_unknown_lead_id_reports_missing(state):
    assert run(state.radar_set_outcome("missing", status="called_answered")) == "missing"


def test_a_converted_or_closed_lead_does_not_change_again(state):
    result = _record(state, "Quiero inscribirme")
    assert run(state.radar_set_outcome(result["id"], status="converted", converted=True)) == "ok"
    assert run(state.radar_set_outcome(result["id"], status="called_answered")) == "final"
    row = run(state.radar_list())[0]
    assert row["status"] == "converted"
    assert row["converted"] == 1


def test_a_number_that_is_not_valid_is_not_recorded(state):
    result = _record(state, "Quiero información", phone="not a phone")
    assert result["status"] == "no_valid_number"
    assert run(state.radar_list()) == []


# ── Metrics ──

def test_metrics_on_an_empty_radar_are_zero_and_not_a_division_error(state):
    m = run(lr.metrics(state))
    assert m["interested"] == 0
    assert m["to_call"] == 0
    assert m["answer_rate"] == 0.0
    assert m["conversion_rate"] == 0.0
    assert m["minutes_to_first_call"] is None


def test_answer_and_conversion_rates(state):
    a = _record(state, "Quiero información", phone="+13035550101", key="m1")["id"]
    b = _record(state, "Quiero inscribirme", phone="+13035550102", key="m2")["id"]
    c = _record(state, "Me interesa el seguro", phone="+13035550103", key="m3")["id"]
    run(state.radar_set_outcome(a, status="called_answered"))
    run(state.radar_set_outcome(b, status="called_answered"))
    run(state.radar_set_outcome(c, status="called_no_answer"))
    run(state.radar_set_outcome(a, status="converted", converted=True))
    m = run(lr.metrics(state))
    assert m["answer_rate"] == pytest.approx(66.7, abs=0.1)      # 2 answered of 3 attempts
    assert m["conversion_rate"] == pytest.approx(33.3, abs=0.1)  # 1 converted of 3 interested


def test_time_to_first_call_is_measured_from_the_reply(state):
    lead = _record(state, "Llámame", key="m4", minutes_ago=45)["id"]
    run(state.radar_set_outcome(lead, status="called_answered"))
    m = run(lr.metrics(state))
    assert m["minutes_to_first_call"] is not None
    assert m["minutes_to_first_call"] >= 45


def test_only_the_first_call_starts_the_clock(state):
    lead = _record(state, "Llámame", key="m5", minutes_ago=10)["id"]
    run(state.radar_set_outcome(lead, status="called_no_answer"))
    first = run(state.radar_list())[0]["first_contact_at"]
    run(state.radar_set_outcome(lead, status="called_answered"))
    assert run(state.radar_list())[0]["first_contact_at"] == first


def test_stale_counts_people_waiting_longer_than_an_hour(state):
    _record(state, "Quiero inscribirme", phone="+13035550111", key="m6", minutes_ago=120)
    _record(state, "Quiero inscribirme", phone="+13035550112", key="m7", minutes_ago=5)
    m = run(lr.metrics(state))
    assert m["to_call"] == 2
    assert m["stale"] == 1


def test_interest_is_counted_per_channel(state):
    _record(state, "Quiero información", phone="+13035550121", key="m8")
    m = run(lr.metrics(state))
    assert m["by_channel"] == {"sms": {"interested": 1, "converted": 0}}
