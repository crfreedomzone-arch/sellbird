"""Lead Radar's reader: how interested does a reply sound? Rules only.

Fictional example replies. Nothing here sends, calls or stores anything."""

import pytest

from sellbird import lead_radar as lr


def prio(text):
    return lr.classify(text).priority


# ── Explicit interest (priority 1) ──

@pytest.mark.parametrize("text", [
    "Quiero información",
    "Me interesa el seguro",
    "Necesito cobertura médica",
    "¿Cuánto me cuesta?",
    "Quiero inscribirme",
    "Llámame, por favor",
    "llamame porfa",
    "Quierooo informacion, gracias",     # repeated letters are read as one
    "I want to enroll",
    "How much does it cost?",
    "Call me please",
    "I'm interested",
])
def test_explicit_interest_is_very_interested(text):
    reading = lr.classify(text)
    assert reading.priority == lr.VERY_INTERESTED
    assert reading.wants_call
    assert reading.headline.startswith("LLAMAR A ESTA PERSONA")


# ── Interested (priority 2) ──

@pytest.mark.parametrize("text", [
    "¿Qué planes ofrecen?",
    "¿Qué necesito para aplicar?",
    "Me pueden explicar cómo funciona?",
    "¿Puedo recibir información?",
    "what plans do you have",
    "how does it work",
])
def test_asking_about_plans_or_process_is_interested(text):
    reading = lr.classify(text)
    assert reading.priority == lr.INTERESTED
    assert reading.wants_call


# ── Needs information (priority 3): a follow-up, not a call list entry ──

@pytest.mark.parametrize("text", [
    "Tengo algunas preguntas",
    "No entiendo cómo funciona",
    "¿Me pueden orientar?",
    "I have some questions",
])
def test_questions_need_information_and_are_not_on_the_call_list(text):
    reading = lr.classify(text)
    assert reading.priority == lr.NEEDS_INFO
    assert not reading.wants_call
    assert reading.headline == ""


# ── Not interested (priority 4) ──

@pytest.mark.parametrize("text", [
    "No me interesa",
    "No gracias",
    "Ya tengo seguro",
    "No necesito información",
    "not interested, thanks",
    "I already have coverage",
])
def test_no_interest_is_not_interested(text):
    reading = lr.classify(text)
    assert reading.priority == lr.NOT_INTERESTED
    assert not reading.opt_out
    assert not reading.wants_call


def test_no_me_interesa_is_not_read_as_interest():
    assert prio("No me interesa") == lr.NOT_INTERESTED
    assert prio("no me interesa") != lr.VERY_INTERESTED


def test_not_interested_is_not_read_as_interest_in_english():
    assert prio("not interested") == lr.NOT_INTERESTED


def test_a_positive_after_a_no_is_read_by_a_person():
    # Says it has cover and also asks for a quote: mixed, so uncertain.
    assert prio("Ya tengo seguro, pero quiero cotizar") == lr.UNCERTAIN


# ── Opt-outs and STOP ──

@pytest.mark.parametrize("text", [
    "STOP",
    "stop por favor",
    "STOP, ayuda",
    "Dar de baja por favor",
    "No me llamen más",
    "No me escriban",
    "unsubscribe",
])
def test_stop_and_opt_outs_are_not_interested_and_set_opt_out(text):
    reading = lr.classify(text)
    assert reading.priority == lr.NOT_INTERESTED
    assert reading.opt_out
    assert not reading.wants_call


def test_opt_out_beats_interest_in_the_same_message():
    # "no me llamen" is a request not to be contacted, even with "quiero info".
    reading = lr.classify("No me llamen, pero quiero información")
    assert reading.opt_out
    assert reading.priority == lr.NOT_INTERESTED


def test_a_bare_baja_is_not_an_opt_out():
    reading = lr.classify("Baja la temperatura en la oficina")
    assert not reading.opt_out


# ── Ambiguous and empty (priority 5): never assumed to be interest ──

@pytest.mark.parametrize("text", ["ok", "gracias", "??", "", "   "])
def test_unclear_messages_are_uncertain(text):
    reading = lr.classify(text)
    assert reading.priority == lr.UNCERTAIN
    assert not reading.wants_call


def test_stop_as_a_normal_word_is_not_an_opt_out():
    reading = lr.classify("Stop by our office next month")
    assert not reading.opt_out
    assert reading.priority == lr.UNCERTAIN


def test_a_message_about_nationality_or_status_alone_is_uncertain():
    assert prio("Soy migrante") == lr.UNCERTAIN
    assert prio("Soy de Honduras") == lr.UNCERTAIN


# ── English and spelling ──

@pytest.mark.parametrize("text", ["cuanto cuesta???", "Cuanto cuesta", "CUANTO CUESTA"])
def test_informal_price_questions_are_read(text):
    assert prio(text) == lr.VERY_INTERESTED


def test_a_misspelling_is_not_claimed_as_interest():
    # Rules do not guess spelling beyond repeated letters: a person reads it.
    assert prio("cuanto kuesta") == lr.UNCERTAIN


# ── Repeated replies and determinism ──

def test_the_same_reply_always_gives_the_same_reading():
    first = lr.classify("Quiero inscribirme")
    second = lr.classify("Quiero inscribirme")
    assert first == second


def test_repeating_a_reply_does_not_change_its_priority():
    assert prio("Llámame") == prio("Llámame") == prio("Llámame")


# ── Ordering ──

def test_call_list_puts_the_most_urgent_first_then_the_longest_wait():
    people = [
        ("info", lr.NEEDS_INFO, 500),
        ("quiero inscribirme", lr.VERY_INTERESTED, 5),
        ("qué planes", lr.INTERESTED, 300),
        ("quiero inscribirme antes", lr.VERY_INTERESTED, 60),
    ]
    ordered = sorted(people, key=lambda p: lr.call_order_key(p[1], p[2]))
    assert [p[0] for p in ordered] == [
        "quiero inscribirme antes", "quiero inscribirme", "qué planes", "info"]


def test_the_reading_is_a_frozen_value():
    reading = lr.classify("Me interesa")
    with pytest.raises(Exception):
        reading.priority = 9
