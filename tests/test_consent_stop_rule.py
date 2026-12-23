"""The opt-out rule: an opt-out word first, then only politeness or "no more".

Fictional replies only. Each reply that must count as an opt-out is in STOP_CASES;
each reply that must not is in NOT_STOP_CASES."""

import pytest

from sellbird import consent

STOP_CASES = [
    "STOP", "Stop.", "stop please", "STOP por favor", "STOP now", "stop, no more texts",
    "BAJA, gracias", "¡BAJA!", "STOP ahora", "no más mensajes",
    "No mas!!!", "dar de baja", "opt out", "Opt out, thanks", "unsubscribe me", "Please stop",
]

NOT_STOP_CASES = [
    "Stop by our office", "End of the month", "baja la temperatura",
    "Me doy de baja del gimnasio", "stop please with the calls at night",
    "alto costo, lo pienso", "no más de tres meses", "sí, me interesa", "no gracias, llámame",
    "Stop by on Tuesday",
]


@pytest.mark.parametrize("text", STOP_CASES)
def test_an_opt_out_is_recognised(text):
    assert consent.is_stop(text) is True, text


@pytest.mark.parametrize("text", NOT_STOP_CASES)
def test_a_reply_that_only_mentions_stopping_is_not_an_opt_out(text):
    assert consent.is_stop(text) is False, text


def test_a_yes_recorded_from_a_clinic_does_not_enable_texts(tmp_path):
    import asyncio, sqlite3
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from sellbird.config import TextingConfig
    from sellbird.state import StateManager
    cfg = SimpleNamespace(texting=TextingConfig(enabled=True),
                          usage=SimpleNamespace(quiet_hours=SimpleNamespace(timezone="America/Denver")))
    sm = StateManager(str(tmp_path / "consent.db"))
    asyncio.run(sm.init_db())
    with sqlite3.connect(sm.db_path) as c:
        c.execute("INSERT INTO prospects (id, first_name, email, phone, status, timezone) "
                  "VALUES ('p1', 'Avery', 'avery@example.com', '(303) 555-0119', 'contacted', 'America/Denver')")
    asyncio.run(sm.add_consent(phone="+13035550119", channel="sms", status="granted", prospect_id="p1",
                               source="clinic", evidence="Clinic letter, fictional"))
    noon = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)
    decision = asyncio.run(consent.check(sm, cfg, channel="sms", phone="+13035550119", prospect_id="p1", now=noon))
    assert decision.allowed is False and decision.code == "no_consent"
