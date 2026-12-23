"""Tests for the standalone receiver's STOP rule (receiver/stop.py).

Same cases as tests/test_consent_and_texts.py, so the two copies cannot drift
silently. Numbers and text here are fictional."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "receiver"))

from stop import STOP_PHRASES, STOP_WORDS, is_stop  # noqa: E402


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


def test_none_and_non_text_are_safe():
    assert not is_stop(None)
    assert not is_stop("   ")


def test_lists_are_lowercase_and_unique():
    for word in STOP_WORDS + STOP_PHRASES:
        assert word == word.lower(), word
    assert len(set(STOP_WORDS)) == len(STOP_WORDS)
    assert len(set(STOP_PHRASES)) == len(STOP_PHRASES)


def test_module_has_no_sellbird_dependency():
    source = (ROOT / "receiver" / "stop.py").read_text(encoding="utf-8")
    imports = [line.strip() for line in source.splitlines()
               if line.strip().startswith(("import ", "from "))]
    assert not any("sellbird" in line for line in imports), imports
