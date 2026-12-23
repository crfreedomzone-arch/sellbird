"""The consent check for calls and texts, and texts through your own Twilio.

No test here talks to Twilio: FakeTwilio records what would have been sent."""

import asyncio
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from sellbird import consent, texting
from sellbird.config import TextingConfig
from sellbird.integrations import twilio
from sellbird.state import StateManager

PHONE = "+13035550119"
NOON = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)      # midday in Denver
NIGHT = datetime(2026, 3, 10, 5, 0, tzinfo=timezone.utc)      # 23:00 the evening before in Denver


def run(coro):
    return asyncio.run(coro)


def _config(**texting_fields):
    return SimpleNamespace(
        texting=TextingConfig(enabled=True, **texting_fields),
        usage=SimpleNamespace(quiet_hours=SimpleNamespace(timezone="America/Denver")))


class FakeTwilio:
    def __init__(self, inbound=(), fail=False, error=None):
        self.sent, self.inbound, self.fail = [], list(inbound), fail
        self.error = error

    async def send(self, to, body):
        if self.error is not None:
            raise self.error
        if self.fail:
            raise twilio.TwilioError("Twilio answered 400: not a mobile number", definitive=True)
        self.sent.append((to, body))
        return {"sid": f"SM{len(self.sent)}", "status": "queued"}

    async def inbound_since(self, since=None, limit=50):
        return list(self.inbound)


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    with sqlite3.connect(sm.db_path) as conn:
        conn.execute("INSERT INTO prospects (id, first_name, email, phone, status, timezone) "
                     "VALUES ('p1', 'Avery', 'avery@example.com', '(303) 555-0119', 'contacted', 'America/Denver')")
    return sm


def _yes(state, channel="sms", phone=PHONE):
    run(state.add_consent(phone=phone, channel=channel, status="granted", prospect_id="p1",
                          source="form", evidence="Ticked the box on the quote form"))


def _check(state, channel="sms", now=NOON, **kw):
    return run(consent.check(state, _config(), channel=channel, phone=kw.pop("phone", PHONE),
                             prospect_id=kw.pop("prospect_id", "p1"), now=now))


# ── The gate ──

def test_phone_numbers_and_stop_words():
    assert consent.normalise_phone("(303) 555-0119") == PHONE == consent.normalise_phone("1-303-555-0119")
    assert consent.normalise_phone("+44 20 7946 0958") == "+442079460958"
    assert consent.normalise_phone("020 7946 0958", "44") == "+442079460958"
    assert consent.normalise_phone("555-0119") == "" and consent.normalise_phone("call me") == ""
    for text in ("STOP", "Stop.", "  quit  ", "UNSUBSCRIBE", "opt out", "Quit",
                 "stop please", "Please stop.", "Stop this now.", "Stop texting me", "unsubscribe me"):
        assert consent.is_stop(text), text
    for text in ("don't stop", "Sure, Saturday works", "", "can you stop by at 3",
                 "Stop by our office", "End of the month", "stop please with the calls at night"):
        assert not consent.is_stop(text), text


def test_no_stored_yes_means_no_first_text(state):
    decision = _check(state)
    assert not decision.allowed and decision.code == consent.NO_CONSENT and not decision.retry
    assert "never sends a first text" in decision.reason
    _yes(state)
    assert _check(state).allowed


def test_a_yes_to_texts_is_not_a_yes_to_calls(state):
    _yes(state, "sms")
    assert _check(state, "sms").allowed
    assert _check(state, "call").code == consent.NO_CONSENT
    _yes(state, "call")
    assert _check(state, "call").allowed
    assert _check(state, "fax").code == "bad_channel"


def test_the_newest_record_wins_and_taking_it_back_blocks(state):
    _yes(state)
    run(state.add_consent(phone=PHONE, channel="sms", status="revoked", evidence="asked us to stop"))
    decision = _check(state)
    assert decision.code == consent.NO_CONSENT and "took back" in decision.reason
    assert [c["status"] for c in run(state.get_consents())] == ["revoked", "granted"]   # nothing is edited


def test_quiet_hours_use_their_clock_and_only_delay(state):
    _yes(state)
    late = _check(state, now=NIGHT)
    assert not late.allowed and late.code == consent.QUIET_HOURS and late.retry
    assert _check(state, now=NOON).allowed
    # Unknown zone: the operator's clock is used.
    with sqlite3.connect(state.db_path) as conn:
        conn.execute("UPDATE prospects SET timezone = ''")
    assert _check(state, now=NIGHT).code == consent.QUIET_HOURS


def test_do_not_contact_and_email_opt_out_beat_a_yes(state):
    _yes(state); _yes(state, "call")
    run(state.block_phone(PHONE, reason="manual", source="you"))
    assert _check(state).code == consent.DO_NOT_CONTACT and _check(state, "call").code == consent.DO_NOT_CONTACT
    assert run(state.unblock_phone(PHONE)) is True
    assert _check(state).allowed
    run(state.update_prospect_status("p1", "opted_out"))
    assert _check(state).code == consent.OPTED_OUT
    assert _check(state, phone="not a number").code == consent.NO_NUMBER


# ── Texts ──

def test_a_text_cannot_even_be_drafted_without_a_yes(state):
    refused = run(texting.draft(state, _config(), prospect_id="p1", body="Hi Avery, 9:30 Saturday works."))
    assert not refused["success"] and refused["code"] == consent.NO_CONSENT
    _yes(state)
    drafted = run(texting.draft(state, _config(), prospect_id="p1", body="Hi Avery,\n 9:30 Saturday works.", by="agent"))
    assert drafted["success"] and drafted["status"] == "pending_review"
    queued = run(state.get_texts())[0]
    assert (queued["phone"], queued["body"], queued["drafted_by"]) == (PHONE, "Hi Avery, 9:30 Saturday works.", "agent")
    assert not run(texting.draft(state, _config(), prospect_id="p1", body="x" * 700))["success"]
    assert not run(texting.draft(state, _config(), prospect_id="p1", body="  "))["success"]


def test_nothing_sends_until_a_person_approves(state):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="9:30 Saturday works."))["id"]
    fake = FakeTwilio()
    assert run(texting.send_approved(state, _config(), client=fake, now=NOON))["sent"] == 0
    assert fake.sent == []
    assert run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON))
    assert report["sent"] == 1
    assert fake.sent == [(PHONE, "9:30 Saturday works. Reply STOP to opt out.")]   # the first text says how to stop
    assert run(state.get_text(text_id))["status"] == "sent"
    assert run(texting.send_approved(state, _config(), client=fake, now=NOON))["sent"] == 0   # never twice
    second = run(texting.draft(state, _config(), prospect_id="p1", body="See you then."))["id"]
    run(state.set_text_status(second, "approved", only_from=("pending_review",)))
    run(texting.send_approved(state, _config(), client=fake, now=NOON))
    assert fake.sent[-1] == (PHONE, "See you then.")


def test_an_approved_text_waits_out_quiet_hours_and_is_held_after_a_stop(state):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="9:30 Saturday works."))["id"]
    run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    fake = FakeTwilio()
    assert run(texting.send_approved(state, _config(), client=fake, now=NIGHT)) == {
        "sent": 0, "blocked": 0, "waiting": 1, "failed": 0}
    assert run(state.get_text(text_id))["status"] == "approved"           # still queued for the morning
    run(state.block_phone(PHONE, reason="opted_out", source="reply STOP"))   # STOP arrives overnight
    assert run(texting.send_approved(state, _config(), client=fake, now=NOON))["blocked"] == 1
    held = run(state.get_text(text_id))
    assert held["status"] == "blocked" and "STOP" in held["error"] and fake.sent == []


def test_texting_off_or_not_connected_sends_nothing(state, monkeypatch):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="Hello"))["id"]
    run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    off = SimpleNamespace(texting=TextingConfig(enabled=False), usage=_config().usage)
    fake = FakeTwilio()
    assert run(texting.send_approved(state, off, client=fake, now=NOON))["sent"] == 0 and fake.sent == []
    for key in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER", "TWILIO_MESSAGING_SERVICE_SID"):
        monkeypatch.delenv(key, raising=False)
    assert run(texting.send_approved(state, _config(), now=NOON))["waiting"] == 1
    assert twilio.TwilioClient.from_env({}) is None
    assert "TWILIO_ACCOUNT_SID" in twilio.connection_problem({})
    assert twilio.connection_problem({"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t"}).startswith("set TWILIO_FROM_NUMBER")
    assert twilio.connection_problem({"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t",
                                      "TWILIO_FROM_NUMBER": "+13035550100"}) == ""


def test_a_twilio_failure_is_recorded_not_retried_blindly(state):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="Hello"))["id"]
    run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    assert run(texting.send_approved(state, _config(), client=FakeTwilio(fail=True), now=NOON))["failed"] == 1
    failed = run(state.get_text(text_id))
    assert failed["status"] == "failed" and "not a mobile number" in failed["error"]


def test_stop_opts_the_number_out_and_cancels_what_was_queued(state):
    _yes(state); _yes(state, "call")
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="Hello"))["id"]
    inbound = [{"sid": "SMin1", "from": "+1 303 555 0119", "body": "Stop", "at": "2026-03-10T17:00:00"}]
    fake = FakeTwilio(inbound=inbound)
    assert run(texting.read_inbound(state, _config(), client=fake)) == {"received": 1, "opted_out": 1}
    assert run(state.get_text(text_id))["status"] == "cancelled"
    assert run(state.phone_blocked(PHONE)) == "opted_out"
    assert _check(state).code == consent.DO_NOT_CONTACT and _check(state, "call").code == consent.DO_NOT_CONTACT
    assert run(state.unblock_phone(PHONE)) is False                      # only they can undo a STOP
    assert run(texting.read_inbound(state, _config(), client=fake))["received"] == 0   # read once


def test_someone_who_texts_first_may_be_answered_unless_that_is_turned_off(state):
    stranger = "+17205550142"
    inbound = [{"sid": "SMin2", "from": stranger, "body": "Do you do Saturdays?", "at": "2026-03-10T17:00:00"}]
    run(texting.read_inbound(state, _config(reply_to_inbound=False), client=FakeTwilio(inbound=inbound)))
    assert run(consent.check(state, _config(), channel="sms", phone=stranger, now=NOON)).code == consent.NO_CONSENT
    inbound[0]["sid"] = "SMin3"
    run(texting.read_inbound(state, _config(), client=FakeTwilio(inbound=inbound)))
    assert run(consent.check(state, _config(), channel="sms", phone=stranger, now=NOON)).allowed
    record = run(state.current_consent(stranger, "sms"))
    assert record["source"] == "inbound_text" and "Do you do Saturdays?" in record["evidence"]
    assert run(consent.check(state, _config(), channel="call", phone=stranger, now=NOON)).code == consent.NO_CONSENT


def test_the_twilio_client_sends_a_form_post_with_basic_auth():
    calls = []

    class Http:
        async def request(self, method, url, auth=None, **kwargs):
            calls.append((method, url, auth, kwargs))
            return SimpleNamespace(status_code=201, json=lambda: {"sid": "SM123", "status": "queued"})

    tw = twilio.TwilioClient("ACtest", "token", from_number="+13035550100", http=Http())
    assert run(tw.send(PHONE, "Hello")) == {"sid": "SM123", "status": "queued"}
    method, url, auth, kwargs = calls[0]
    assert (method, auth) == ("POST", ("ACtest", "token"))
    assert url == "https://api.twilio.com/2010-04-01/Accounts/ACtest/Messages.json"
    assert kwargs["data"] == {"To": PHONE, "Body": "Hello", "From": "+13035550100"}


# ── The dashboard and the agent ──

def _seed(client):
    run(StateManager(str(client.db_path)).init_db())
    with sqlite3.connect(client.db_path) as conn:
        conn.execute("INSERT INTO prospects (id, first_name, email, phone, status) "
                     "VALUES ('p1', 'Avery', 'avery@example.com', '303-555-0119', 'contacted')")


def test_recording_a_yes_needs_evidence_and_the_check_reports_why(client):
    _seed(client)
    assert client.post("/api/consent/check", json={"channel": "sms", "prospect_id": "p1"}).json()["code"] == "no_consent"
    assert client.post("/api/texts", json={"prospect_id": "p1", "body": "Hello"}).status_code == 409
    assert client.post("/api/consent", json={"prospect_id": "p1", "channel": "sms"}).status_code == 400
    ok = client.post("/api/consent", json={"prospect_id": "p1", "channel": "sms",
                                           "evidence": "Ticked the box on the quote form"}).json()
    assert ok == {"success": True, "phone": PHONE, "channel": "sms", "status": "granted"}
    drafted = client.post("/api/texts", json={"prospect_id": "p1", "body": "Hello"}).json()
    data = client.get("/api/texting").json()
    assert [t["id"] for t in data["pending"]] == [drafted["id"]]
    assert data["consents"][0]["first_name"] == "Avery" and data["enabled"] is False
    # Texting is off in a fresh config: approving queues it and sends nothing.
    approved = client.post(f"/api/texts/{drafted['id']}/approve").json()
    assert approved["status"] == "approved" and approved["report"]["sent"] == 0
    assert client.post(f"/api/texts/{drafted['id']}/approve").status_code == 409
    blocked = client.post("/api/phone-blocks", json={"phone": "303 555 0119"}).json()
    assert blocked["cancelled"] == 1
    assert client.post("/api/consent/check", json={"channel": "sms", "prospect_id": "p1"}).json()["code"] == "do_not_contact"
    assert client.post("/api/phone-blocks/remove", json={"phone": PHONE}).status_code == 200


def test_the_agent_may_draft_and_ask_but_never_approve_or_record_a_yes():
    from sellbird.agent_policy import agent_may
    assert agent_may("GET", "/api/texting") and agent_may("POST", "/api/texts")
    assert agent_may("POST", "/api/consent/check") and agent_may("POST", "/api/phone-blocks")
    assert not agent_may("POST", "/api/texts/t1/approve")
    assert not agent_may("POST", "/api/consent")
    assert not agent_may("POST", "/api/phone-blocks/remove")


# ── Optional HP STOP gate inside send_approved (no gate = unchanged behaviour) ──

class _FakeGate:
    def __init__(self, allowed, code="", reason=""):
        self._d = SimpleNamespace(allowed=allowed, code=code, reason=reason)
        self.calls = 0

    def check(self, phone, now=None):
        self.calls += 1
        return self._d


def _approved_text(state, body="9:30 Saturday works."):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body=body))["id"]
    run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    return text_id


def test_gate_that_allows_lets_the_text_go(state):
    text_id = _approved_text(state)
    fake = FakeTwilio()
    gate = _FakeGate(True)
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON, sms_gate=gate))
    assert report["sent"] == 1 and gate.calls == 1
    assert run(state.get_text(text_id))["status"] == "sent"


def test_a_stop_from_the_hp_blocks_the_text_for_good(state):
    text_id = _approved_text(state)
    fake = FakeTwilio()
    gate = _FakeGate(False, "stop_received", "this number replied STOP")
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON, sms_gate=gate))
    assert report["blocked"] == 1 and fake.sent == []
    held = run(state.get_text(text_id))
    assert held["status"] == "blocked" and "STOP" in held["error"]


def test_an_unreachable_hp_holds_the_text_and_sends_nothing(state):
    text_id = _approved_text(state)
    fake = FakeTwilio()
    gate = _FakeGate(False, "hp_unavailable", "could not verify STOP status; SMS held")
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON, sms_gate=gate))
    assert report["waiting"] == 1 and fake.sent == []
    assert run(state.get_text(text_id))["status"] == "approved"   # still queued, retried later


# ── HP STOP gate connected to the send path (fail closed; no network) ──

def _fake_hp(monkeypatch, handler):
    import httpx
    import sellbird.sync_client as sc
    real = sc.HpSyncClient
    monkeypatch.setattr(sc, "HpSyncClient",
                        lambda base, token: real(base, token, transport=httpx.MockTransport(handler)))


def _hp_env(monkeypatch):
    monkeypatch.setenv(texting.HP_SYNC_URL_ENV, "http://100.78.65.35:8787")
    monkeypatch.setenv(texting.HP_SYNC_TOKEN_ENV, "t" * 40)
    monkeypatch.setattr(texting, "_HP_GATES", {})


def test_without_hp_configuration_every_text_is_held(state, monkeypatch):
    monkeypatch.delenv(texting.HP_SYNC_URL_ENV, raising=False)
    monkeypatch.delenv(texting.HP_SYNC_TOKEN_ENV, raising=False)
    monkeypatch.setattr(texting, "_HP_GATES", {})
    text_id = _approved_text(state)
    fake = FakeTwilio()
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON,
                                       sms_gate=texting.hp_sms_gate(state, _config())))
    assert report["waiting"] == 1 and fake.sent == []
    assert run(state.get_text(text_id))["status"] == "approved"


def test_unreachable_hp_holds_the_text(state, monkeypatch):
    _hp_env(monkeypatch)

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    _fake_hp(monkeypatch, down)
    text_id = _approved_text(state)
    fake = FakeTwilio()
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON,
                                       sms_gate=texting.hp_sms_gate(state, _config())))
    assert report["waiting"] == 1 and fake.sent == []
    assert run(state.get_text(text_id))["status"] == "approved"


def test_a_stop_from_the_hp_is_saved_in_sellbird_and_blocks_the_text(state, monkeypatch):
    _hp_env(monkeypatch)
    rows = [{"id": 31, "dedupe_key": "stop-31", "event_type": "stop", "phone": PHONE}]

    def handler(request):
        if request.url.path == "/sync/pending":
            return httpx.Response(200, json=rows)
        return httpx.Response(200, json={"acked": 1})

    _fake_hp(monkeypatch, handler)
    text_id = _approved_text(state)
    fake = FakeTwilio()
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON,
                                       sms_gate=texting.hp_sms_gate(state, _config())))
    assert report["blocked"] == 1 and fake.sent == []
    assert run(state.get_text(text_id))["status"] == "blocked"
    assert run(state.phone_blocked(PHONE))   # saved in the Sellbird database, not only in memory


# ── Ambiguous vs definitive provider errors: an ambiguous text is never resent ──

class _ErrClient:
    def __init__(self, exc):
        self._exc = exc
        self.calls = 0

    async def send(self, to, body):
        self.calls += 1
        raise self._exc


class _AllowAll:
    def check(self, phone, now=None):
        from sellbird.sms_gate import ALLOWED
        return ALLOWED


def _eztexting_error(definitive):
    from sellbird.eztexting import EzTextingError
    return EzTextingError("provider said something", definitive=definitive)


def test_a_timeout_is_unknown_and_is_not_marked_failed(state):
    text_id = _approved_text(state)
    client = _ErrClient(_eztexting_error(definitive=False))
    report = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=_AllowAll()))
    assert report["unknown"] == 1 and report["failed"] == 0 and client.calls == 1
    assert run(state.get_text(text_id))["status"] == "unknown"


def test_a_definitive_refusal_is_failed_and_may_be_retried(state):
    text_id = _approved_text(state)
    client = _ErrClient(_eztexting_error(definitive=True))
    report = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=_AllowAll()))
    assert report["failed"] == 1 and "unknown" not in report
    assert run(state.get_text(text_id))["status"] == "failed"


def test_an_unexpected_error_is_unknown_not_retried(state):
    text_id = _approved_text(state)
    client = _ErrClient(RuntimeError("boom"))
    report = run(texting.send_approved(state, _config(), client=client, now=NOON, sms_gate=_AllowAll()))
    assert report["unknown"] == 1
    assert run(state.get_text(text_id))["status"] == "unknown"


def test_a_text_cut_off_while_sending_becomes_unknown_and_is_never_resent(state):
    from sellbird.send_recovery import recover_interrupted
    text_id = _approved_text(state)
    run(state.set_text_status(text_id, "sending", only_from=("approved",)))   # crash after the claim
    counts = run(recover_interrupted(state))
    assert counts["texts_unknown"] == 1
    assert run(state.get_text(text_id))["status"] == "unknown"
    fake = FakeTwilio()
    report = run(texting.send_approved(state, _config(), client=fake, now=NOON, sms_gate=_AllowAll()))
    assert report.get("sent", 0) == 0 and fake.sent == []


# ── Twilio errors: a refusal is failed, anything ambiguous is unknown and never resent ──

def _queued_text(state):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="Hello"))["id"]
    run(state.set_text_status(text_id, "approved", only_from=("pending_review",)))
    return text_id


@pytest.mark.parametrize("error", [
    twilio.TwilioError("Twilio could not be reached (ReadTimeout)", definitive=False),
    twilio.TwilioError("Twilio answered 500: internal", definitive=False),
    twilio.TwilioError("Twilio answered 429: too many", definitive=False),
])
def test_an_ambiguous_twilio_error_is_unknown_not_failed(state, error):
    text_id = _queued_text(state)
    report = run(texting.send_approved(state, _config(), client=FakeTwilio(error=error), now=NOON))
    assert report.get("unknown") == 1 and report["failed"] == 0
    assert run(state.get_text(text_id))["status"] == "unknown"


def test_a_definitive_twilio_refusal_stays_failed(state):
    text_id = _queued_text(state)
    error = twilio.TwilioError("Twilio answered 400: bad number", definitive=True)
    report = run(texting.send_approved(state, _config(), client=FakeTwilio(error=error), now=NOON))
    assert report["failed"] == 1 and report.get("unknown", 0) == 0
    assert run(state.get_text(text_id))["status"] == "failed"


def test_an_unknown_twilio_text_is_not_sent_again_on_the_next_run(state):
    text_id = _queued_text(state)
    first = FakeTwilio(error=twilio.TwilioError("Twilio could not be reached (ReadTimeout)"))
    run(texting.send_approved(state, _config(), client=first, now=NOON))
    second = FakeTwilio()
    run(texting.send_approved(state, _config(), client=second, now=NOON))
    assert second.sent == []
    assert run(state.get_text(text_id))["status"] == "unknown"


def test_the_client_marks_timeouts_ambiguous_and_4xx_definitive():
    class Timeout:
        async def request(self, method, url, auth=None, **kwargs):
            raise RuntimeError("timed out")

    class Answer:
        def __init__(self, code):
            self.code = code

        async def request(self, method, url, auth=None, **kwargs):
            return SimpleNamespace(status_code=self.code, json=lambda: {"message": "x"})

    with pytest.raises(twilio.TwilioError) as timeout:
        run(twilio.TwilioClient("ACtest", "t", from_number="+1", http=Timeout()).send(PHONE, "Hi"))
    assert timeout.value.definitive is False

    for code in (400, 401, 403, 404, 422):
        with pytest.raises(twilio.TwilioError) as refused:
            run(twilio.TwilioClient("ACtest", "t", from_number="+1", http=Answer(code)).send(PHONE, "Hi"))
        assert refused.value.definitive is True, code

    for code in (429, 500, 503):
        with pytest.raises(twilio.TwilioError) as ambiguous:
            run(twilio.TwilioClient("ACtest", "t", from_number="+1", http=Answer(code)).send(PHONE, "Hi"))
        assert ambiguous.value.definitive is False, code


# ── Inbound texts from Twilio: deduplication by sid, STOP never lost ──

FROM_A = "+15550100601"   # fictional
FROM_B = "+15550100602"


def _in(sid, body="Sí, quiero info", frm=FROM_A, at="2026-12-22T10:00:00"):
    return {"sid": sid, "from": frm, "body": body, "at": at}


def _count_in(state, phone):
    async def go():
        async with state._connect() as db:
            async with db.execute("SELECT COUNT(*), GROUP_CONCAT(provider_sid) FROM texts "
                                  "WHERE direction='in' AND phone=?", (phone,)) as c:
                return await c.fetchone()
    return run(go())


def test_a_new_message_is_stored_once_with_its_sid(state):
    client = FakeTwilio(inbound=[_in("SMnew1")])
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))["received"] == 1
    assert _count_in(state, FROM_A) == (1, "SMnew1")


def test_the_same_sid_seen_again_is_not_stored_twice(state):
    client = FakeTwilio(inbound=[_in("SMdup1")])
    run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    again = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert again["received"] == 0
    assert _count_in(state, FROM_A)[0] == 1


def test_two_different_messages_from_the_same_number_are_both_kept(state):
    client = FakeTwilio(inbound=[_in("SMone", "Hola"), _in("SMtwo", "Llámeme", at="2026-12-22T10:05:00")])
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))["received"] == 2
    assert _count_in(state, FROM_A)[0] == 2


def test_an_empty_sid_is_still_processed_and_stored_once(state):
    msg = _in("", "Hola sin id")
    client = FakeTwilio(inbound=[msg])
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))["received"] == 1
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))["received"] == 0
    count, sids = _count_in(state, FROM_A)
    assert count == 1 and sids.startswith("noid:")


def test_a_stop_with_an_empty_sid_still_opts_the_number_out(state):
    client = FakeTwilio(inbound=[_in("", "STOP")])
    report = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert report["opted_out"] == 1
    assert run(state.phone_blocked(FROM_A)) != ""


def test_a_failure_part_way_does_not_lose_the_stop(state, monkeypatch):
    client = FakeTwilio(inbound=[_in("SMstop1", "BAJA")])
    original = state.block_phone
    calls = {"n": 0}

    async def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk busy")
        return await original(*args, **kwargs)

    monkeypatch.setattr(state, "block_phone", flaky)
    with pytest.raises(RuntimeError):
        run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    # The marker row was not written, so the next run handles the STOP again.
    assert _count_in(state, FROM_A)[0] == 0
    report = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert report["opted_out"] == 1
    assert _count_in(state, FROM_A) == (1, "SMstop1")


def test_the_client_reads_every_page_of_inbound_texts():
    pages = {
        "/2010-04-01/Accounts/ACtest/Messages.json?PageSize=2": {
            "messages": [{"sid": "SM1", "direction": "inbound", "from": FROM_A, "body": "a",
                          "date_sent": "Mon, 22 Dec 2026 10:00:00 +0000"}],
            "next_page_uri": "/2010-04-01/Accounts/ACtest/Messages.json?PageSize=2&Page=1&PageToken=x"},
        "/2010-04-01/Accounts/ACtest/Messages.json?PageSize=2&Page=1&PageToken=x": {
            "messages": [{"sid": "SM2", "direction": "inbound", "from": FROM_B, "body": "b",
                          "date_sent": "Mon, 22 Dec 2026 10:01:00 +0000"}],
            "next_page_uri": ""},
    }
    urls = []

    class Http:
        async def request(self, method, url, auth=None, **kwargs):
            urls.append(url)
            if "PageToken" in url:
                body = pages["/2010-04-01/Accounts/ACtest/Messages.json?PageSize=2&Page=1&PageToken=x"]
            else:
                body = pages["/2010-04-01/Accounts/ACtest/Messages.json?PageSize=2"]
            return SimpleNamespace(status_code=200, json=lambda: body)

    tw = twilio.TwilioClient("ACtest", "token", from_number="+13035550100", http=Http())
    got = run(tw.inbound_since(None, limit=2))
    assert [m["sid"] for m in got] == ["SM1", "SM2"]
    assert len(urls) == 2 and "PageToken" in urls[1]


def test_too_many_pages_refuses_and_does_not_advance(state, monkeypatch):
    monkeypatch.setattr(twilio, "MAX_PAGES", 2)

    class Endless:
        async def request(self, method, url, auth=None, **kwargs):
            body = {"messages": [], "next_page_uri": "/2010-04-01/Accounts/ACtest/Messages.json?Page=9"}
            return SimpleNamespace(status_code=200, json=lambda: body)

    tw = twilio.TwilioClient("ACtest", "token", from_number="+13035550100", http=Endless())
    with pytest.raises(twilio.TwilioError):
        run(tw.inbound_since(None, limit=50))


# ── Inbound texts from a number that cannot be normalised: kept for review, never matched or blocked ──

BAD_FROM = "not-a-phone-555"   # fictional, cannot be normalised


def _review_rows(state):
    async def go():
        async with state._connect() as db:
            async with db.execute("SELECT provider_sid, phone, body, status, error, created_at FROM texts "
                                  "WHERE status = 'review' ORDER BY created_at") as c:
                return [tuple(r) for r in await c.fetchall()]
    return run(go())


def _blocks(state):
    async def go():
        async with state._connect() as db:
            async with db.execute("SELECT COUNT(*) FROM phone_blocks") as c:
                return (await c.fetchone())[0]
    return run(go())


def test_an_unrecognised_number_is_kept_for_review_not_lost(state):
    client = FakeTwilio(inbound=[{"sid": "SMbad1", "from": BAD_FROM, "body": "Me interesa",
                                  "at": "2026-12-22T10:00:00"}])
    report = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert report["review"] == 1 and report.get("received", 0) == 0
    rows = _review_rows(state)
    assert len(rows) == 1
    sid, phone, body, status, error, created = rows[0]
    assert (sid, phone, body, status) == ("SMbad1", BAD_FROM, "Me interesa", "review")
    assert error == "unrecognised number: needs a human decision"
    assert created == "2026-12-22T10:00:00"


def test_repeating_the_read_does_not_duplicate_the_review_item(state):
    client = FakeTwilio(inbound=[{"sid": "SMbad2", "from": BAD_FROM, "body": "Hola",
                                  "at": "2026-12-22T10:00:00"}])
    run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    again = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert again.get("review", 0) == 0
    assert len(_review_rows(state)) == 1


def test_a_stop_from_an_unrecognised_number_is_only_a_possible_request(state):
    _yes(state)
    text_id = run(texting.draft(state, _config(), prospect_id="p1", body="Hello"))["id"]
    client = FakeTwilio(inbound=[{"sid": "SMbad3", "from": BAD_FROM, "body": "BAJA",
                                  "at": "2026-12-22T10:00:00"}])
    report = run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    assert report["review"] == 1 and report.get("opted_out", 0) == 0
    row = _review_rows(state)[0]
    assert row[3] == "review" and row[4].startswith("possible STOP")
    # No block, no consent change, and the queued text for PHONE is not cancelled.
    assert _blocks(state) == 0
    assert run(state.get_text(text_id))["status"] != "cancelled"
    assert run(state.phone_blocked(PHONE)) == ""


def test_a_missing_number_is_kept_with_its_sid_and_not_repeated(state):
    client = FakeTwilio(inbound=[{"sid": "SMbad4", "from": "", "body": "Info", "at": "2026-12-22T11:00:00"}])
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))["review"] == 1
    assert run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client)).get("review", 0) == 0
    rows = _review_rows(state)
    assert len(rows) == 1 and rows[0][0] == "SMbad4" and rows[0][1] == ""


def test_the_sender_never_picks_up_a_review_item(state):
    client = FakeTwilio(inbound=[{"sid": "SMbad5", "from": BAD_FROM, "body": "Hola",
                                  "at": "2026-12-22T10:00:00"}])
    run(texting.read_inbound(state, _config(reply_to_inbound=False), client=client))
    sender = FakeTwilio()
    run(texting.send_approved(state, _config(), client=sender, now=NOON))
    assert sender.sent == []
