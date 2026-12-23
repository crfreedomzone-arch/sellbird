"""The opt-out rule: an opt-out word first, then only politeness or "no more".

Fictional replies only. Each reply that must count as an opt-out is in STOP_CASES;
each reply that must not is in NOT_STOP_CASES."""

import pytest

from sellbird import consent

STOP_CASES = [
    "STOP", "Stop.", "stop please", "STOP por favor", "STOP now", "stop, no more texts",
    "BAJA, gracias", "¡BAJA!", "STOP, ayuda", "STOP ahora", "no más mensajes",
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
