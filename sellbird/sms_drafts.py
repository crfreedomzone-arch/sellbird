"""Drafts for the SMS outreach: intro texts, the first automatic reply, handoff,
STOP and HELP. Placeholders only: no names, numbers or links are written here.

Nothing is sent from this module. A campaign uses these drafts only after a
person approves its exact text. Fill the placeholders when preparing a campaign:
{first_name} {agent_name} {business} {video_url} {whatsapp_url}.
"""

from __future__ import annotations

from sellbird.consent import _fold, is_stop

DRAFTS = {
    "intro_es": "Hola {first_name}, soy {agent_name} de {business}. Le envío un video corto sobre ACA 2027: {video_url} Responda STOP para no recibir más mensajes.",
    "intro_en": "Hi {first_name}, {agent_name} from {business}. Short video on ACA 2027: {video_url} Reply STOP to opt out.",
    "first_reply_es": "Gracias por responder. Soy un asistente automático de {business}. Para hablar con una persona responda AGENTE o escriba a {whatsapp_url}. Responda STOP para no recibir más mensajes.",
    "first_reply_en": "Thanks for replying. I am an automated assistant for {business}. To talk to a person, reply AGENT or write to {whatsapp_url}. Reply STOP to opt out.",
    "handoff_es": "Le paso con {agent_name} de {business}. Puede escribirle por WhatsApp: {whatsapp_url}",
    "handoff_en": "I am passing you to {agent_name} at {business}. You can write on WhatsApp: {whatsapp_url}",
    "help_es": "{business}: le enviamos información sobre ACA 2027. Responda STOP para dejar de recibir mensajes, o AGENTE para hablar con una persona.",
    "help_en": "{business}: we send information about ACA 2027. Reply STOP to stop messages, or AGENT to talk to a person.",
    "stop_es": "Listo, no le enviaremos más mensajes de {business}. Gracias.",
    "stop_en": "Done, {business} will not send you more messages. Thank you.",
}

_HELP_WORDS = {"help", "ayuda"}
_HANDOFF_WORDS = {"agent", "agente", "human", "persona", "humano"}


def render(key: str, **fields: str) -> str:
    return DRAFTS[key].format(**fields)


def auto_reply(body: str, lang: str = "es") -> dict:
    """What to reply to an inbound text. Returns {"kind": ..., "text": ...}.

    STOP is checked first and always wins. Nothing here sends a message; the caller
    queues the reply for approval, as with any other text."""
    suffix = "es" if lang == "es" else "en"
    if is_stop(body):
        return {"kind": "stop", "key": f"stop_{suffix}"}
    words = set(_fold(body).replace("?", " ").replace("!", " ").replace(".", " ").split())
    if words & _HELP_WORDS and len(words) <= 2:
        return {"kind": "help", "key": f"help_{suffix}"}
    if words & _HANDOFF_WORDS and len(words) <= 3:
        return {"kind": "handoff", "key": f"handoff_{suffix}"}
    return {"kind": "first_reply", "key": f"first_reply_{suffix}"}
