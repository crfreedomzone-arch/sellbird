"""SMS campaigns with manual approval.

Every test uses the temporary database that conftest.py assigns, and a fake
provider that only records calls. Nothing is sent and no provider is contacted.
Phone numbers are fictional (555-01xx)."""

import asyncio
from pathlib import Path

import pytest

from datetime import datetime, timezone

from sellbird import campaigns as C
from sellbird import consent as consent_mod
from sellbird.config import load_config
from tests._outbound_override import outbound_override
from sellbird.state import StateManager

GOOD_BODY = ("Hola, soy Ana de Ejemplo Seguros. ¿Le ayudo a revisar sus opciones "
             "de cobertura? Responda CALL si prefiere una llamada. Reply STOP to opt out.")
PHONE_A = "5550100101"
PHONE_B = "5550100102"


class FakeProvider:
    def __init__(self, fail_on=None):
        self.sent = []
        self.fail_on = fail_on

    def ready(self) -> bool:
        return True

    def send(self, message):
        if self.fail_on == message.to:
            raise RuntimeError("simulated provider error")
        self.sent.append(message)
        return f"ref-{len(self.sent)}"


# A fixed daytime moment for the quiet-hours check, so results never depend on the clock.
DAYTIME = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)


TEMPLATE = Path(__file__).resolve().parents[1] / "sellbird.yaml"


def _fictional_config():
    """A configuration built from the versioned template and the code's defaults, with the
    ACA consumer line switched on. It never reads sellbird.local.yaml (the owner's own
    file, git-ignored), so the tests run the same on any clone."""
    base = load_config(config_path=str(TEMPLATE))
    icp = base.icp.model_copy(update={"model": "consumer", "lines": ["aca"]})
    return base.model_copy(update={"icp": icp})


@pytest.fixture
def config():
    # Test-only copy that allows texting the lines, so the mechanics can be tested.
    return outbound_override(_fictional_config())


def test_consumer_lines_are_blocked_by_default_in_the_defaults_used_here():
    default = _fictional_config()
    assert default.icp.lines == ["aca"]
    for line in default.icp.lines:
        assert C.outbound_allowed(default, line) is False
        with pytest.raises(C.OutboundBlocked):
            C.require_outbound(default, line)
    assert C.outbound_allowed(default, "not_a_line") is False


@pytest.fixture
def state():
    s = StateManager()
    asyncio.run(s.init_db())
    return s


def run(coro):
    return asyncio.run(coro)


async def add_consumer(state, cid, phone, *, line="aca", sheet="51-100.xlsx", row=2, dnc=0):
    async with state._connect() as db:
        await db.execute(
            "INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
            "source_sheet, source_row, import_batch_id, do_not_contact) "
            "VALUES (?, ?, ?, 'prospect', ?, 'active', ?, ?, 'batch-test', ?)",
            (cid, f"Persona {cid}", phone, line, sheet, row, dnc))
        await db.commit()


async def grant_sms(state, phone):
    await state.add_consent(phone=consent_mod.normalise_phone(phone, "1"), channel="sms",
                            status="granted", source="form", recorded_by="test")
    # The commercial gate needs the documented consent: exact words, who obtained it, source, scope.
    from sellbird import consent_form
    async with state._connect() as db:
        async with db.execute("SELECT id FROM consumers WHERE phone = ?", (phone,)) as cursor:
            rows = await cursor.fetchall()
    for (cid,) in rows:
        await consent_form.record(state, cid, channel="sms", action="grant", obtained_by="Cliente de prueba",
                                  documented_by="test", source="formulario",
                                  words="Sí, quiero recibir mensajes sobre seguros ACA", scope="aca")


async def ready_campaign(state, config, *, name="Campaña de prueba", body=GOOD_BODY):
    cid = await C.create(state, name=name, line="aca", objective="Ofrecer una revisión",
                         config=config, body=body)
    await C.prepare_audience(state, cid, config)
    return cid


async def full_approval(state, config, cid):
    result = await C.submit(state, cid, config, by="Ana")
    assert result["status"] == C.PENDING_APPROVAL, result
    await C.review_recipients(state, cid, by="Ana")
    return await C.approve(state, cid, by="Ana", reason="revisado")


async def status_of(state, cid):
    return (await C._campaign(state, cid))["status"]


def seed(state):
    async def go():
        await add_consumer(state, "c1", PHONE_A, row=2)
        await grant_sms(state, PHONE_A)
    run(go())


# ── transitions and the approval gate ──

def test_a_draft_cannot_be_sent_and_the_provider_is_not_called(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)
        assert await status_of(state, cid) == C.DRAFT

    run(go())
    assert provider.sent == []


def test_a_rejected_campaign_cannot_be_sent(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await C.submit(state, cid, config, by="Ana")
        await C.reject(state, cid, by="Ana", reason="no es el momento")
        assert await status_of(state, cid) == C.REJECTED
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert provider.sent == []


def test_a_pending_campaign_cannot_be_sent(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await C.submit(state, cid, config, by="Ana")
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert provider.sent == []


def test_the_full_path_sends_only_after_approval_and_only_once(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        assert await status_of(state, cid) == C.APPROVED
        result = await C.send_approved(state, cid, config, provider, now=DAYTIME)
        assert result == {"sent": 1, "held": 0, "failed": 0, "status": C.COMPLETED}
        assert await status_of(state, cid) == C.COMPLETED
        # A second run must not send the same campaign again.
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert len(provider.sent) == 1


def test_changing_the_text_after_approval_invalidates_it(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        await C.set_body(state, cid, GOOD_BODY.replace("cobertura", "protección"), by="Ana")
        assert await status_of(state, cid) == C.DRAFT
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert provider.sent == []


def test_a_text_changed_without_the_normal_path_is_still_refused(state, config):
    """The approval itself checks the stored text, not only the status."""
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        async with state._connect() as db:  # bypass set_body on purpose
            await db.execute("UPDATE sms_campaigns SET body = ? WHERE id = ?",
                             (GOOD_BODY + " Extra.", cid))
            await db.commit()
        with pytest.raises(C.ApprovalError, match="text changed"):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)
        assert await status_of(state, cid) == C.DRAFT

    run(go())
    assert provider.sent == []


def test_changing_the_audience_after_approval_invalidates_it(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        await C.set_criteria(state, cid, {"relation": ["prospect"]}, by="Ana")
        assert await status_of(state, cid) == C.DRAFT
        with pytest.raises(C.TransitionError):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert provider.sent == []


def test_a_changed_recipient_list_is_refused_even_without_the_normal_path(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        await add_consumer(state, "c2", PHONE_B, row=3)
        await grant_sms(state, PHONE_B)
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        async with state._connect() as db:  # someone edits the stored list directly
            await db.execute("UPDATE campaign_recipients SET decision = 'excluded' "
                             "WHERE campaign_id = ? AND consumer_id = 'c2'", (cid,))
            await db.commit()
        with pytest.raises(C.ApprovalError, match="no longer match"):
            await C.send_approved(state, cid, config, provider, now=DAYTIME)

    run(go())
    assert provider.sent == []


def test_an_approval_cannot_be_reused_for_another_campaign(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        first = await ready_campaign(state, config, name="Primera")
        first_approval = await full_approval(state, config, first)
        second = await ready_campaign(state, config, name="Segunda")
        await full_approval(state, config, second)
        async with state._connect() as db:  # try to send the second with the first's approval
            await db.execute("UPDATE sms_campaigns SET approval_id = ? WHERE id = ?", (first_approval, second))
            await db.commit()
        with pytest.raises(C.ApprovalError, match="another campaign"):
            await C.send_approved(state, second, config, provider)

    run(go())
    assert provider.sent == []


def test_an_agent_cannot_approve(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        await C.submit(state, cid, config, by="Ana")
        with pytest.raises(C.ApprovalError):
            await C.review_recipients(state, cid, by="agent")
        with pytest.raises(C.ApprovalError):
            await C.approve(state, cid, by="agent")

    run(go())


def test_approval_needs_a_review_of_the_current_recipients(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        await C.submit(state, cid, config, by="Ana")
        with pytest.raises(C.ApprovalError, match="review"):
            await C.approve(state, cid, by="Ana")

    run(go())


def test_without_a_provider_nothing_changes(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        with pytest.raises(C.NotConnected):
            await C.send_approved(state, cid, config, C.NullProvider())
        assert await status_of(state, cid) == C.APPROVED

    run(go())


def test_a_provider_error_is_recorded_for_that_recipient(state, config):
    async def go():
        await add_consumer(state, "c1", PHONE_A, row=2)
        await add_consumer(state, "c2", PHONE_B, row=3)
        await grant_sms(state, PHONE_A)
        await grant_sms(state, PHONE_B)
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        provider = FakeProvider(fail_on=consent_mod.normalise_phone(PHONE_B, "1"))
        result = await C.send_approved(state, cid, config, provider, now=DAYTIME)
        # An ambiguous provider error is "unknown": it may have been accepted, so it is never resent.
        assert result["sent"] == 1 and result.get("unknown") == 1 and result["failed"] == 0
        assert result["status"] == C.COMPLETED
        rows = await C._recipients(state, cid)
        assert {r["send_status"] for r in rows} == {"sent", "unknown"}

    run(go())


# ── audience, exclusions and duplicates ──

def test_a_consumer_without_a_recorded_yes_is_excluded_with_the_reason(state, config):
    async def go():
        await add_consumer(state, "c1", PHONE_A, row=2)  # no consent recorded
        cid = await ready_campaign(state, config)
        view = await C.preview(state, cid, config)
        assert view["recipient_count"] == 0
        assert view["excluded_by_reason"] == {"no consent": 1}
        assert "no stored yes" in view["recipients"][0]["reason"]

    run(go())


def test_a_consumer_marked_do_not_contact_is_excluded(state, config):
    async def go():
        await add_consumer(state, "c1", PHONE_A, row=2, dnc=1)
        await grant_sms(state, PHONE_A)
        cid = await ready_campaign(state, config)
        view = await C.preview(state, cid, config)
        assert view["recipient_count"] == 0
        assert view["excluded_by_reason"] == {"do_not_contact": 1}

    run(go())


def test_stop_excludes_the_contact_from_later_campaigns(state, config):
    seed(state)

    async def go():
        first = await ready_campaign(state, config, name="Primera")
        await full_approval(state, config, first)
        kind = await C.record_inbound(state, phone=PHONE_A, text="STOP")
        assert kind == "stop"
        later = await ready_campaign(state, config, name="Posterior")
        view = await C.preview(state, later, config)
        assert view["recipient_count"] == 0
        assert view["excluded_by_reason"] == {"suppressed": 1}
        result = await C.submit(state, later, config, by="Ana")
        assert result["status"] == C.DRAFT
        assert "no recipient is eligible" in result["problems"][0]

    run(go())


def test_duplicate_phones_are_flagged_and_never_merged(state, config):
    async def go():
        await add_consumer(state, "c1", PHONE_A, row=2)
        await add_consumer(state, "c2", PHONE_A, row=9)
        await grant_sms(state, PHONE_A)
        cid = await ready_campaign(state, config)
        view = await C.preview(state, cid, config)
        assert view["recipient_count"] == 1
        assert view["excluded_by_reason"] == {"duplicate_phone": 1}
        assert set(view["duplicate_phones"][consent_mod.normalise_phone(PHONE_A, "1")]) == {"c1", "c2"}
        rows = await C._recipients(state, cid)
        assert {r["consumer_id"] for r in rows} == {"c1", "c2"}  # both kept, traceable to their rows
        assert {r["source_row"] for r in rows} == {2, 9}

    run(go())


def test_recipients_keep_their_original_sheet_and_row(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        rows = await C._recipients(state, cid)
        assert rows[0]["source_sheet"] == "51-100.xlsx"
        assert rows[0]["source_row"] == 2
        assert rows[0]["import_batch_id"] == "batch-test"

    run(go())


# ── text validation and the preview ──

def test_the_text_must_have_the_opt_out_line_and_no_prices(state):
    assert C.validate_body(GOOD_BODY) == []
    no_stop = C.validate_body("Hola, le escribo sobre su cobertura.")
    assert any("opt-out" in p for p in no_stop)
    priced = C.validate_body("Ahorre $50 al mes. Reply STOP to opt out.")
    assert any("'$'" in p or "$" in p for p in priced)
    assert C.validate_body("Hola {nombre}. Reply STOP to opt out.")
    assert C.validate_body("") == ["the text is empty"]


def test_the_preview_shows_what_a_person_must_check(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        view = await C.preview(state, cid, config)
        assert view["name"] == "Campaña de prueba"
        assert view["line"] == "aca"
        assert view["body"] == GOOD_BODY
        assert view["recipient_count"] == 1
        assert view["body_problems"] == []
        assert "sending number pending" in view["sender"]
        assert view["cost_estimate"].startswith("not available")
        assert view["segments_per_message"] == C.segments(GOOD_BODY) >= 1
        assert view["criteria"] == {}

    run(go())


def test_a_draft_with_no_text_is_refused_at_submit(state, config):
    async def go():
        cid = await C.create(state, name="Sin texto", line="aca", objective="x", config=config)
        result = await C.submit(state, cid, config, by="Ana")
        assert result["status"] == C.DRAFT
        assert result["problems"] == ["no text yet"]

    run(go())


def test_an_unknown_line_is_refused_at_creation(state, config):
    async def go():
        with pytest.raises(C.CampaignError, match="not a line"):
            await C.create(state, name="x", line="shop", objective="x", config=config)

    run(go())


# ── the schema and the isolation ──

def test_the_campaign_tables_exist_in_the_temporary_database(state):
    async def go():
        async with state._connect() as db:
            async with db.execute("SELECT name FROM sqlite_master WHERE type = 'table'") as cursor:
                names = {row[0] for row in await cursor.fetchall()}
        return names

    names = run(go())
    for table in ("sms_campaigns", "campaign_recipients", "campaign_approvals",
                  "sms_messages", "sms_suppressions"):
        assert table in names


def test_no_state_is_shared_between_tests(state, config):
    async def go():
        async with state._connect() as db:
            async with db.execute("SELECT COUNT(*) FROM sms_campaigns") as cursor:
                return (await cursor.fetchone())[0]

    assert run(go()) == 0


# ── the command line, end to end, with no provider ──

def _cli(monkeypatch, capsys, *args):
    import sys

    import sellbird.config as config_module
    from sellbird import cli

    # The CLI loads its own configuration; give it the same fictional one as the tests.
    monkeypatch.setattr(config_module, "load_config", lambda *a, **k: _fictional_config())
    monkeypatch.setattr(sys, "argv", ["sellbird", "campaigns", *args])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code or 0
    return code, capsys.readouterr().out


def test_cli_refuses_an_sms_campaign_to_a_consumer_line(state, monkeypatch, capsys):
    code, out = _cli(monkeypatch, capsys, "new", "--name", "Simulación", "--line", "aca",
                     "--objective", "Revisión", "--body", GOOD_BODY, "--by", "Ana")
    assert code == 1 and "inbound only" in out
    assert "Created" not in out


def _status(state, cid):
    async def go():
        return await status_of(state, cid)
    return go()


def test_cli_stop_reply_is_recorded_and_suppresses_the_number(state, monkeypatch, capsys):
    seed(state)
    code, out = _cli(monkeypatch, capsys, "inbound", "--phone", PHONE_A, "--text", "STOP")
    assert code == 0 and "suppressed everywhere" in out

    async def go():
        return await C._row(state, "SELECT reason FROM sms_suppressions WHERE phone = ?",
                            (consent_mod.normalise_phone(PHONE_A, "1"),))

    assert run(go())["reason"] == "stop"


# ── HP STOP gate on campaign sends (fake gate, fake provider, temp database) ──

class _Gate:
    def __init__(self, allowed, code="", reason=""):
        self._d = type("D", (), {"allowed": allowed, "code": code, "reason": reason})()

    def check(self, phone, now=None):
        return self._d


def test_campaign_gate_that_denies_holds_the_recipient_and_sends_nothing(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        return await C.send_approved(state, cid, config, provider, now=DAYTIME,
                                     sms_gate=_Gate(False, "stop_received", "replied STOP"))

    result = run(go())
    assert result["sent"] == 0 and result["held"] == 1
    assert provider.sent == []


def test_campaign_gate_that_allows_sends_once(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        return await C.send_approved(state, cid, config, provider, now=DAYTIME, sms_gate=_Gate(True))

    assert run(go())["sent"] == 1
    assert len(provider.sent) == 1


def test_campaign_with_hp_unreachable_pauses_in_waiting_hp_and_sends_nothing(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        result = await C.send_approved(state, cid, config, provider, now=DAYTIME,
                                       sms_gate=_Gate(False, "hp_unavailable", "HP unreachable"))
        rows = await C._recipients(state, cid)
        async with state._connect() as db:
            async with db.execute("SELECT status FROM sms_campaigns WHERE id = ?", (cid,)) as c:
                status = (await c.fetchone())[0]
        return cid, result, rows, status

    cid, result, rows, status = run(go())
    assert result["status"] == C.WAITING_HP
    assert result["sent"] == 0 and result["held"] == 0       # paused, not held: nothing was decided per person
    assert status == C.WAITING_HP
    assert [r["send_status"] for r in rows] == ["not_sent"]  # still eligible for a later resume
    assert provider.sent == []


def test_resume_sends_the_paused_recipients_once_when_hp_answers(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        await C.send_approved(state, cid, config, provider, now=DAYTIME,
                              sms_gate=_Gate(False, "hp_unavailable", "HP unreachable"))
        first = await C.resume(state, cid, config, provider, now=DAYTIME, sms_gate=_Gate(True))
        with pytest.raises(C.TransitionError):   # COMPLETED cannot be resumed: nothing is sent twice
            await C.resume(state, cid, config, provider, now=DAYTIME, sms_gate=_Gate(True))
        return first

    first = run(go())
    assert first["status"] == C.COMPLETED and first["sent"] == 1
    assert len(provider.sent) == 1


def test_resume_without_the_stop_gate_is_refused_and_sends_nothing(state, config):
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        await C.send_approved(state, cid, config, provider, now=DAYTIME,
                              sms_gate=_Gate(False, "hp_unavailable", "HP unreachable"))
        with pytest.raises(C.NotConnected):
            await C.resume(state, cid, config, provider, now=DAYTIME, sms_gate=None)
        return await C._recipients(state, cid)

    rows = run(go())
    assert [r["send_status"] for r in rows] == ["not_sent"]
    assert provider.sent == []


def test_resume_refuses_a_campaign_that_is_not_waiting(state, config):
    seed(state)

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        with pytest.raises(C.TransitionError):
            await C.resume(state, cid, config, FakeProvider(), now=DAYTIME, sms_gate=_Gate(True))

    run(go())


def test_a_recipient_marked_sending_is_never_sent_again_and_recovers_as_unknown(state, config):
    from sellbird.send_recovery import recover_interrupted
    seed(state)
    provider = FakeProvider()

    async def go():
        cid = await ready_campaign(state, config)
        await full_approval(state, config, cid)
        # Simulate a crash right after the 'sending' mark, before the provider answered.
        rows = await C._recipients(state, cid)
        async with state._connect() as db:
            await db.execute("UPDATE campaign_recipients SET send_status = 'sending' WHERE id = ?",
                             (rows[0]["id"],))
            await db.execute("UPDATE sms_campaigns SET status = 'SENDING' WHERE id = ?", (cid,))
            await db.commit()
        counts = await recover_interrupted(state)
        result = await C.resume(state, cid, config, provider, now=DAYTIME, sms_gate=_Gate(True))
        after = await C._recipients(state, cid)
        return counts, result, after

    counts, result, after = run(go())
    assert counts == {"texts_unknown": 0, "recipients_unknown": 1, "campaigns_waiting_hp": 1}
    assert [r["send_status"] for r in after] == ["unknown"]
    assert result["sent"] == 0 and provider.sent == []


def test_recovery_is_idempotent(state, config):
    from sellbird.send_recovery import recover_interrupted

    async def go():
        first = await recover_interrupted(state)
        second = await recover_interrupted(state)
        return first, second

    first, second = run(go())
    assert second == {"texts_unknown": 0, "recipients_unknown": 0, "campaigns_waiting_hp": 0}
