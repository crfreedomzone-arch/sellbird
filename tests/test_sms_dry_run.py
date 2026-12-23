"""Dry run of the SMS path, end to end, on a temporary database. Fictional contacts
and a fake Twilio client: nothing is sent to anyone."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from sellbird import sms_drafts, send_recovery, texting
from sellbird.config import TextingConfig
from sellbird.integrations import twilio
from sellbird.sms_gate import ALLOWED
from sellbird.state import StateManager

PHONE = "+13035550119"
NOON = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)


def run(coro):
    return asyncio.run(coro)


def _config():
    return SimpleNamespace(
        texting=TextingConfig(enabled=True),
        usage=SimpleNamespace(quiet_hours=SimpleNamespace(timezone="America/Denver")))


class FakeTwilio:
    def __init__(self, inbound=(), error=None):
        self.sent, self.inbound, self.error = [], list(inbound), error

    async def send(self, to, body):
        if self.error is not None:
            raise self.error
        self.sent.append((to, body))
        return {"sid": f"SM{len(self.sent)}", "status": "queued"}

    async def inbound_since(self, since=None, limit=50):
        return list(self.inbound)


class AllowAll:
    def check(self, phone, now=None):
        return ALLOWED


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "dry_run.db"))
    run(sm.init_db())
    with sqlite3.connect(sm.db_path) as conn:
        conn.execute("INSERT INTO prospects (id, first_name, email, phone, status, timezone) "
                     "VALUES ('p1', 'Avery', 'avery@example.com', '(303) 555-0119', 'contacted', 'America/Denver')")
    run(sm.add_consent(phone=PHONE, channel="sms", status="granted", prospect_id="p1",
                       source="form", evidence="Ticked the box on the quote form"))
    return sm


def _approved(state, body="Ejemplo: su cita es el sábado."):
    tid = run(texting.draft(state, _config(), prospect_id="p1", body=body))["id"]
    run(state.set_text_status(tid, "approved", only_from=("pending_review",)))
    return tid


def _inbound(sid, body, from_=PHONE):
    return {"sid": sid, "from": from_, "body": body, "at": "2026-03-10T18:05:00+00:00"}


def test_simulated_send_marks_the_text_sent_once(state):
    tid = _approved(state)
    client = FakeTwilio()
    report = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert report["sent"] == 1 and len(client.sent) == 1
    assert run(state.get_text(tid))["status"] == "sent"
    again = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert again.get("sent", 0) == 0 and len(client.sent) == 1


def test_a_repeated_inbound_message_is_stored_once(state):
    client = FakeTwilio(inbound=[_inbound("SMdup0001", "Sí, me interesa"),
                                 _inbound("SMdup0001", "Sí, me interesa")])
    run(texting.read_inbound(state, _config(), client=client))
    run(texting.read_inbound(state, _config(), client=client))
    with sqlite3.connect(state.db_path) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM texts WHERE provider_sid = 'SMdup0001'").fetchone()[0]
    assert rows == 1


def test_stop_blocks_the_number_and_nothing_is_sent_after(state):
    client = FakeTwilio(inbound=[_inbound("SMstop001", "STOP por favor")])
    run(texting.read_inbound(state, _config(), client=client))
    refused = run(texting.draft(state, _config(), prospect_id="p1", body="Otro mensaje de prueba."))
    assert "id" not in refused          # no text is even drafted once the number has opted out
    report = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert client.sent == [] and report.get("sent", 0) == 0


def test_help_gets_the_help_draft_and_nothing_is_sent_by_itself(state):
    client = FakeTwilio(inbound=[_inbound("SMhelp001", "HELP")])
    run(texting.read_inbound(state, _config(), client=client))
    assert client.sent == []
    assert sms_drafts.auto_reply("HELP")["key"] == "help_es"


def test_an_unknown_number_waits_for_review_and_is_not_matched(state):
    client = FakeTwilio(inbound=[_inbound("SMunk0001", "Hola, soy nuevo", from_="12")])
    run(texting.read_inbound(state, _config(), client=client))
    with sqlite3.connect(state.db_path) as conn:
        status = conn.execute("SELECT status FROM texts WHERE provider_sid = 'SMunk0001'").fetchone()
    assert status and status[0] == "review"


def test_an_ambiguous_error_becomes_unknown_and_is_never_resent(state):
    tid = _approved(state)
    client = FakeTwilio(error=RuntimeError("connection reset"))
    run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert run(state.get_text(tid))["status"] == "unknown"
    client.error = None
    run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert client.sent == []


def test_a_text_cut_off_while_sending_is_recovered_as_unknown(state):
    tid = _approved(state)
    run(state.set_text_status(tid, "sending", only_from=("approved",)))
    counts = run(send_recovery.recover_interrupted(state))
    assert counts == {"texts_unknown": 1}
    assert run(state.get_text(tid))["status"] == "unknown"
    client = FakeTwilio()
    run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=AllowAll()))
    assert client.sent == []
