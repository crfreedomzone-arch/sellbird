"""Spanish opt-out words count as STOP; ordinary sentences containing them do not.

Pure function checks: no database, no provider, nothing sent."""

import pytest

from sellbird import consent


@pytest.mark.parametrize("text", ["BAJA", "Baja.", "baja", "alto", "ALTO!", "dar de baja",
                                  "Darme de baja", "no más", "No mas", "no quiero más",
                                  "No quiero mas", "quitenme de la lista", "no más mensajes"])
def test_spanish_opt_outs_are_stop(text):
    assert consent.is_stop(text) is True


@pytest.mark.parametrize("text", ["baja la temperatura", "Me doy de baja del gimnasio",
                                  "Stop by our office", "sí, me interesa", "no gracias, llámame",
                                  "alto costo", "no más de tres meses"])
def test_sentences_that_only_contain_the_words_are_not_stop(text):
    assert consent.is_stop(text) is False


# ── Regression: case, accents, spaces and punctuation at either end ──

@pytest.mark.parametrize("text", [
    "¡BAJA!", "BAJA!!!", "¡baja!", "baja...", "  Baja  ", "\tbaja\n", "\"baja\"",
    "¿Alto?", "ALTO.", "NO MÁS", "no más!", "No Más.", "no mas!!!", "No MAS",
    "¡Dar de baja!", "darme de baja.", "NO QUIERO MÁS", "no quiero mas?",
    "¡QUÍTENME DE LA LISTA!", "STOP!!", "  stop  ", "unsubscribe.", "CANCEL!",
])
def test_case_accents_spaces_and_outer_punctuation_do_not_matter(text):
    assert consent.is_stop(text) is True


@pytest.mark.parametrize("text", [
    "baja la temperatura", "¡baja la temperatura!", "Me doy de baja del gimnasio",
    "no más de tres meses", "alto costo, lo pienso", "Stop by our office",
    "no más, gracias pero llámame mañana", "sí, me interesa", "¿cuánto cuesta?",
    "bajar", "altos", "no mases",
])
def test_inner_text_and_near_misses_are_not_stop(text):
    assert consent.is_stop(text) is False
