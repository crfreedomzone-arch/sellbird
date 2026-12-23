"""SMS drafts and automatic replies. Placeholders only; nothing is sent."""

import re

import pytest

from sellbird import sms_drafts as d

SAMPLE = dict(first_name="Ana", agent_name="Operadora", business="Ejemplo Seguros",
              video_url="https://example.com/video", whatsapp_url="https://example.com/wa")


@pytest.mark.parametrize("key", ["intro_es", "intro_en"])
def test_an_intro_fits_one_sms_and_offers_stop(key):
    text = d.render(key, **SAMPLE)
    assert len(text) <= 160, (key, len(text))
    assert "STOP" in text


@pytest.mark.parametrize("key", list(d.DRAFTS))
def test_drafts_hold_placeholders_not_real_names_or_links(key):
    raw = d.DRAFTS[key]
    assert "http" not in raw            # links come in through {video_url} or {whatsapp_url}
    assert not re.search(r"\b[A-Z][a-z]+ Ruiz\b|Carlos", raw)


@pytest.mark.parametrize("key", [k for k in d.DRAFTS if k.endswith(("_es", "_en"))])
def test_every_draft_renders_with_the_sample_fields(key):
    assert d.render(key, **SAMPLE)


@pytest.mark.parametrize("body,kind", [
    ("STOP", "stop"), ("STOP por favor", "stop"), ("¡BAJA!", "stop"),
    ("HELP", "help"), ("ayuda", "help"),
    ("AGENTE", "handoff"), ("quiero hablar con una persona", "first_reply"),
    ("sí, me interesa", "first_reply"), ("Stop by our office", "first_reply"),
])
def test_the_reply_kind_for_each_inbound(body, kind):
    assert d.auto_reply(body)["kind"] == kind


def test_stop_wins_over_help_and_agent():
    assert d.auto_reply("STOP, ayuda")["kind"] == "stop"
    assert d.auto_reply("STOP")["kind"] == "stop"


def test_english_replies_use_the_english_drafts():
    assert d.auto_reply("HELP", lang="en")["key"] == "help_en"
    assert d.auto_reply("STOP", lang="en")["key"] == "stop_en"
