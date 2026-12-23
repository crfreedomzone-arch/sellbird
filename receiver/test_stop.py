"""Self-contained tests for stop.py, for running in staging on the HP.

Looks for stop.py next to this file, so it works the same in the repository
and in /srv/homelab/sellbird/receiver/staging. Same cases as
tests/test_receiver_stop.py. Fictional data only."""

import ast
from pathlib import Path

from stop import STOP_PHRASES, STOP_WORDS, is_stop

HERE = Path(__file__).resolve().parent


def test_keyword_stops_match_whole_message():
    for text in ("STOP", "Stop.", "  quit  ", "UNSUBSCRIBE", "opt out", "Quit", "stop!", "END"):
        assert is_stop(text), text


def test_phrases_that_ask_to_stop_match_whole_message():
    for text in ("stop please", "Please stop.", "Stop this now.", "Stop texting me",
                 "unsubscribe me", "take me off"):
        assert is_stop(text), text


def test_ordinary_sentences_starting_with_stop_words_do_not_match():
    for text in ("don't stop", "Sure, Saturday works", "", "can you stop by at 3",
                 "Stop by our office", "End of the month", "stop please with the calls at night",
                 "Cancel my appointment for Friday"):
        assert not is_stop(text), text


def test_none_and_blank_are_safe():
    assert not is_stop(None)
    assert not is_stop("   ")


def test_lists_are_lowercase_and_unique():
    for word in STOP_WORDS + STOP_PHRASES:
        assert word == word.lower(), word
    assert len(set(STOP_WORDS)) == len(STOP_WORDS)
    assert len(set(STOP_PHRASES)) == len(STOP_PHRASES)


def test_stop_module_imports_only_the_standard_library():
    tree = ast.parse((HERE / "stop.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert names <= {"__future__", "re", "unicodedata"}, names   # standard library only


# Same cases as tests/test_consent_spanish_stop.py (keep the two in step).
import pytest as _pytest


@_pytest.mark.parametrize("text", [
    "BAJA", "Baja.", "baja", "alto", "ALTO!", "dar de baja", "Darme de baja", "no más", "No mas",
    "no quiero más", "No quiero mas", "quitenme de la lista", "no más mensajes",
    "¡BAJA!", "BAJA!!!", "¡baja!", "baja...", "  Baja  ", "\tbaja\n", "\"baja\"",
    "¿Alto?", "ALTO.", "NO MÁS", "no más!", "No Más.", "no mas!!!", "No MAS",
    "¡Dar de baja!", "darme de baja.", "NO QUIERO MÁS", "no quiero mas?",
    "¡QUÍTENME DE LA LISTA!", "STOP!!", "  stop  ", "unsubscribe.", "CANCEL!",
])
def test_spanish_and_punctuation_variants_are_stop(text):
    assert is_stop(text) is True


@_pytest.mark.parametrize("text", [
    "baja la temperatura", "¡baja la temperatura!", "Me doy de baja del gimnasio",
    "no más de tres meses", "alto costo, lo pienso", "Stop by our office",
    "no más, gracias pero llámame mañana", "sí, me interesa", "¿cuánto cuesta?",
    "bajar", "altos", "no mases",
])
def test_inner_text_and_near_misses_are_not_stop(text):
    assert is_stop(text) is False
