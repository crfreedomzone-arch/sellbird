"""STOP detection for the standalone EZ Texting receiver.

A copy of the rule in sellbird/consent.py, kept dependency-free so the receiver
can run on its own machine without importing Sellbird. Keep the two in step:
receiver/test_stop.py checks the same cases as the Sellbird tests.

The whole message must match, after case, accents, outer spaces and outer
punctuation are ignored. Inner text is compared as written: "Stop by our office",
"baja la temperatura" or "Me doy de baja del gimnasio" are not opt-outs.
"""

from __future__ import annotations

import re
import unicodedata

# Single keywords a carrier or a person sends to stop. "baja" (leave) and "alto" (stop) are Spanish.
STOP_WORDS = ("stop", "stopall", "unsubscribe", "cancel", "end", "quit", "optout", "revoke",
              "baja", "alto")

# Whole-message requests that unambiguously ask for no more texts.
STOP_PHRASES = (
    "opt out", "stop please", "please stop", "stop this now",
    "stop texting", "stop texting me", "stop messaging me", "stop sending me",
    "stop sending texts", "unsubscribe me", "take me off",
    # Spanish opt-outs (whole message, lowercase, no final punctuation).
    "dar de baja", "darme de baja", "no más", "no mas", "no más mensajes", "no mas mensajes",
    "no quiero más", "no quiero mas", "quitenme de la lista",
)


def _fold(text: str) -> str:
    """Lowercase, accents removed, spaces collapsed: the form every STOP word is compared in."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", plain).strip().lower()


_EDGE_PUNCTUATION = re.compile(r"^[\W_]+|[\W_]+$")   # ¡ ¿ ! ? . , ; : " ' and the like, at either end
_STOP_WORDS_FOLDED = frozenset(_fold(w) for w in STOP_WORDS)
_STOP_PHRASES_FOLDED = frozenset(_fold(p) for p in STOP_PHRASES)


def is_stop(text: str) -> bool:
    """True when the whole inbound text is an opt-out request."""
    cleaned = _EDGE_PUNCTUATION.sub("", _fold(str(text or "")))
    return cleaned in _STOP_WORDS_FOLDED or cleaned in _STOP_PHRASES_FOLDED
