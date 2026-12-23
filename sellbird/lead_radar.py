"""Lead Radar, part 1: read one reply and say how interested the sender sounds.

Rules only: no model call, no network, no sending. Reads Spanish and English,
accents and repeated letters ignored ("quierooo" reads as "quiero").

The categories, most urgent first:

1  very interested   asks to be called, asks the price, or wants to sign up
2  interested        asks what the plans are, how it works, what they need
3  needs information has questions, does not understand, wants guidance
4  not interested    says no, or already has cover; an opt-out also sets opt_out
5  uncertain         no clear intent, or positive and negative mixed: a person
                     reads it. It is never counted as interest.

Interest and permission are separate. A reading never grants consent to send
anything; the consent gate in ``sellbird.consent`` decides that.

Nationality, origin and immigration status are never read as interest: a
message about them alone is uncertain.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

VERY_INTERESTED, INTERESTED, NEEDS_INFO, NOT_INTERESTED, UNCERTAIN = 1, 2, 3, 4, 5

LABELS = {
    VERY_INTERESTED: "very_interested",
    INTERESTED: "interested",
    NEEDS_INFO: "needs_information",
    NOT_INTERESTED: "not_interested",
    UNCERTAIN: "uncertain",
}

# A STOP word counts only as the first word, followed by nothing or a polite
# tail ("STOP por favor", "STOP, ayuda"). "Stop by our office" is not an opt-out.
STOP_FIRST = ("stop", "stopall", "unsubscribe", "optout", "parar")
STOP_TAILS = ("", "please", "pls", "plz", "now", "ahora", "ya", "por favor", "porfa", "gracias",
              "thanks", "thank you", "ayuda", "help", "no mas", "no more")

# Opt-out phrases, normalised. A bare "baja" is not one ("baja la temperatura"),
# so only the full phrases count.
OPT_OUT = (
    "remove me", "do not contact", "dont contact",
    "dont call", "dont text", "dar de baja", "darme de baja", "dame de baja", "dar baja",
    "no me escriban", "no me llamen", "no me contacten", "no mas mensajes", "no mas llamadas",
    "no mas contacto", "dejen de escribirme", "dejen de llamarme", "quitenme", "eliminenme",
    "borrenme", "no me molesten",
)

NOT_INTERESTED_PHRASES = (
    "no me interesa", "no interesa", "no gracias", "no thanks", "no thank you", "not interested",
    "no necesito", "no necesito nada", "dont need", "do not need", "no need", "ya tengo seguro",
    "ya tengo cobertura", "already have", "i have insurance", "no quiero", "dont want",
    "no quiero nada", "no estoy interesado", "no estoy interesada",
)

VERY_INTERESTED_PHRASES = (
    "llamame", "llamenme", "marcame", "marquenme", "call me", "quiero inscribirme", "inscribirme",
    "quiero aplicar", "quiero contratar", "quiero el seguro", "sign me up", "enroll me",
    "i want to enroll", "i want to sign up", "cuanto cuesta", "cuanto es", "cuanto sale",
    "cuanto me cuesta", "how much", "what does it cost", "what is the price", "cuanto vale",
    "quiero informacion", "quiero informarme", "quiero una cotizacion", "quiero cotizar",
    "cotizame", "cotizacion", "me interesa", "estoy interesado", "estoy interesada",
    "i am interested", "i m interested", "necesito cobertura", "necesito un seguro",
    "necesito seguro", "need coverage", "need insurance", "i need coverage", "i need insurance",
)

INTERESTED_PHRASES = (
    "que planes", "cuales planes", "que plan", "que opciones", "cuales opciones",
    "que necesito para", "que necesito", "que documentos", "como funciona", "como aplico",
    "como me inscribo", "puedo recibir", "me pueden explicar", "me podrian explicar",
    "puede explicarme", "what plans", "which plans", "what options", "how does it work",
    "how do i apply", "what do i need", "what do i need to apply", "can i get information",
    "can you explain", "tell me more",
)

NEEDS_INFO_PHRASES = (
    "tengo preguntas", "tengo una pregunta", "tengo unas preguntas", "tengo algunas preguntas",
    "tengo varias preguntas", "algunas preguntas", "tengo dudas", "no entiendo", "no entiendo como",
    "me pueden orientar", "me puede orientar", "necesito orientacion", "necesito ayuda",
    "i have questions", "i have some questions", "some questions", "i have a question",
    "i dont understand", "dont understand", "can you guide me", "can someone help me",
    "help me understand",
)


@dataclass(frozen=True)
class Reading:
    priority: int
    label: str
    reason: str
    opt_out: bool = False

    @property
    def wants_call(self) -> bool:
        """Show this person on the call list (priorities 1 and 2 only)."""
        return self.priority in (VERY_INTERESTED, INTERESTED)

    @property
    def headline(self) -> str:
        if self.priority == VERY_INTERESTED:
            return "LLAMAR A ESTA PERSONA: HA MANIFESTADO INTERÉS EN ACA."
        if self.priority == INTERESTED:
            return "LLAMAR A ESTA PERSONA: PREGUNTA POR LOS PLANES."
        return ""


def normalise(text: str) -> str:
    """Lower case, no accents, letters and spaces only, runs of a letter cut to two."""
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).lower()
    folded = re.sub(r"[^a-z0-9]+", " ", folded)
    folded = re.sub(r"([a-z])\1+", r"\1", folded)
    return " ".join(folded.split())


def _has(text: str, phrases) -> str:
    """The first phrase that appears as whole words in the text, or ''."""
    for phrase in phrases:
        if re.search(rf"(?<![a-z0-9]){re.escape(normalise(phrase))}(?![a-z0-9])", text):
            return phrase
    return ""


def _without(text: str, phrases) -> str:
    """The text with every listed phrase cut out, so "no me interesa" leaves no "me interesa"."""
    for phrase in phrases:
        text = re.sub(rf"(?<![a-z0-9]){re.escape(normalise(phrase))}(?![a-z0-9])", " ", text)
    return " ".join(text.split())


def classify(text: str) -> Reading:
    """Read one reply. The same text always gives the same reading."""
    norm = normalise(text)
    if not norm:
        return Reading(UNCERTAIN, LABELS[UNCERTAIN], "empty message: nothing to read")

    words = norm.split(" ")
    stop_word = words[0] if words[0] in STOP_FIRST and " ".join(words[1:]) in STOP_TAILS else ""
    opt = _has(norm, OPT_OUT) or stop_word
    if opt:
        return Reading(NOT_INTERESTED, LABELS[NOT_INTERESTED],
                       f"asked not to be contacted ('{opt}'): no more messages or calls",
                       opt_out=True)

    negative = _has(norm, NOT_INTERESTED_PHRASES)
    # Positive phrases are looked for after the negative ones are cut out.
    rest = _without(norm, NOT_INTERESTED_PHRASES)
    very = _has(rest, VERY_INTERESTED_PHRASES)
    interested = _has(rest, INTERESTED_PHRASES)
    needs = _has(rest, NEEDS_INFO_PHRASES)
    positive = very or interested or needs

    if negative and positive:
        return Reading(UNCERTAIN, LABELS[UNCERTAIN],
                       f"says no ('{negative}') and also '{positive}': a person must read it")
    if negative:
        return Reading(NOT_INTERESTED, LABELS[NOT_INTERESTED], f"says no ('{negative}')")
    if very:
        return Reading(VERY_INTERESTED, LABELS[VERY_INTERESTED], f"asks for a call or the price ('{very}')")
    # Questions beat "how does it work": "no entiendo cómo funciona" is confusion, not a buying question.
    if needs:
        return Reading(NEEDS_INFO, LABELS[NEEDS_INFO], f"has questions ('{needs}')")
    if interested:
        return Reading(INTERESTED, LABELS[INTERESTED], f"asks how it works or what the plans are ('{interested}')")
    return Reading(UNCERTAIN, LABELS[UNCERTAIN], "no clear intent in the message: a person must read it")


def call_order_key(priority: int, minutes_waiting: float) -> tuple:
    """Sort key for the call list: most urgent first, then the longest wait first."""
    return (priority, -float(minutes_waiting))


async def record_reply(state, *, phone: str, body: str, received_at: str, dedup_key: str,
                       channel: str = "sms", prospect_id: str = "", country: str = "1") -> dict:
    """Read one reply and store it. Returns {"status": ..., "priority": ..., "id": ...}.

    A number on the do-not-contact list still gets a row, so the reply is kept as evidence,
    but the row is never put on the call list. An opt-out reply records the opt-out and
    does not change consent: the consent gate owns that."""
    from sellbird.consent import normalise_phone

    number = normalise_phone(phone, country)
    if not number:
        return {"status": "no_valid_number", "priority": None, "id": None}

    reading = classify(body)
    blocked = await state.phone_blocked(number)
    if reading.opt_out and not blocked:
        # Blocking only ever restricts: a STOP now stops every channel for this number.
        await state.block_phone(number, reason="opted_out", source="lead_radar reply")
        blocked = "opted_out"
    if blocked:
        status = "blocked"
    elif reading.priority in (VERY_INTERESTED, INTERESTED):
        status = "new"
    elif reading.priority == NEEDS_INFO:
        status = "follow_up"
    elif reading.priority == NOT_INTERESTED:
        status = "closed_no_interest"
    else:
        status = "manual_review"

    lead_id = await state.radar_record(
        dedup_key=dedup_key, phone=number, prospect_id=prospect_id, channel=channel,
        message=str(body or ""), priority=reading.priority, label=reading.label,
        reason=reading.reason if not blocked else f"{reading.reason}; number is blocked: no call",
        opt_out=reading.opt_out, received_at=received_at, status=status)
    return {"status": status if lead_id else "duplicate", "priority": reading.priority, "id": lead_id}


async def call_list(state, limit: int = 100) -> list[dict]:
    """People to call now: priorities 1 and 2, not blocked, not yet handled. Most urgent first,
    then the longest wait. Nothing is dialled: this only orders the list."""
    rows = await state.radar_list(limit=1000)
    waiting = [r for r in rows if r["status"] == "new" and r["priority"] in (VERY_INTERESTED, INTERESTED)
               and not r["opt_out"]]
    # A number blocked after its reply was recorded (a later STOP, a do-not-contact entry) drops off.
    waiting = [r for r in waiting if not await state.phone_blocked(r["phone"])]
    waiting.sort(key=lambda r: call_order_key(r["priority"], _minutes_since(r["received_at"])))
    return waiting[:limit]


def _minutes_since(stamp: str) -> float:
    from datetime import datetime, timezone
    try:
        then = datetime.fromisoformat(str(stamp))
    except ValueError:
        return 0.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - then).total_seconds() / 60)


async def metrics(state, *, stale_minutes: float = 60.0) -> dict:
    """Commercial numbers for the radar. Read only.

    - interested: replies with priority 1 or 2 that are not blocked.
    - to_call: people on the call list now.
    - stale: people still waiting longer than ``stale_minutes`` (follow-up at risk).
    - minutes_to_first_call: average from the reply to the first call attempt.
    - answer_rate: answered / attempted calls (0 when nothing was attempted).
    - conversion_rate: converted / interested (0 when there is no one interested).
    - by_channel: converted and interested per channel.
    """
    rows = await state.radar_list(limit=5000)
    interested = []
    for r in rows:
        if r["priority"] in (VERY_INTERESTED, INTERESTED) and not r["opt_out"] \
                and not await state.phone_blocked(r["phone"]):
            interested.append(r)
    queue = await call_list(state, limit=5000)
    stale = [r for r in queue if _minutes_since(r["received_at"]) > stale_minutes]

    attempts = [r for r in rows if r["status"] in ("called_answered", "called_no_answer", "converted")
                and r["first_contact_at"]]
    minutes = [_minutes_between(r["received_at"], r["first_contact_at"]) for r in attempts]
    answered = sum(1 for r in rows if r["status"] in ("called_answered", "converted"))
    no_answer = sum(1 for r in rows if r["status"] == "called_no_answer")
    converted = [r for r in interested if r["converted"]]

    by_channel: dict[str, dict] = {}
    for r in interested:
        bucket = by_channel.setdefault(r["channel"] or "sms", {"interested": 0, "converted": 0})
        bucket["interested"] += 1
        bucket["converted"] += 1 if r["converted"] else 0

    def pct(part, whole):
        return round(100.0 * part / whole, 1) if whole else 0.0

    return {
        "interested": len(interested),
        "to_call": len(queue),
        "stale": len(stale),
        "minutes_to_first_call": round(sum(minutes) / len(minutes), 1) if minutes else None,
        "answer_rate": pct(answered, answered + no_answer),
        "conversion_rate": pct(len(converted), len(interested)),
        "by_channel": by_channel,
    }


def _minutes_between(start: str, end: str) -> float:
    from datetime import datetime, timezone

    def parse(value):
        stamp = datetime.fromisoformat(str(value))
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp

    try:
        return max(0.0, (parse(end) - parse(start)).total_seconds() / 60)
    except ValueError:
        return 0.0
