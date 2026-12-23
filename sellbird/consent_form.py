"""Consent by channel, recorded by a person from the consumer's file.

Each channel is its own yes, recorded separately. Nothing is inferred from a name, a list,
a source file or a date. A record keeps what was said and who documented it:

- status: granted, revoked or stop (a STOP text, or a withdrawal by the person)
- source: de_palabra, llamada, formulario or otro (how the yes was given)
- evidence (JSON): the person's exact words, who obtained it, the scope, and the channel

Stored in the existing consents table. No schema change.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sellbird import consent as consent_mod
from sellbird import consumers as C

CHANNELS = ("sms", "call", "whatsapp", "email")
ACTIONS = ("grant", "revoke", "stop")
SOURCES = ("de_palabra", "llamada", "formulario", "otro")
STATUS_AUTHORISED = "autorizado"
STATUS_PENDING = "pendiente_de_verificacion"
STATUS_NOT_AUTHORISED = "no_autorizado"
STATUS_NO_CONTACT = "sin_dato_de_contacto"
STATUS_LABEL = {
    STATUS_AUTHORISED: "Autorizado",
    STATUS_PENDING: "Pendiente de verificación",
    STATUS_NOT_AUTHORISED: "No autorizado",
    STATUS_NO_CONTACT: "Sin dato de contacto",
}


class ConsentFormError(ValueError):
    """A consent the form refuses to store."""


def _contact_key(row: dict, channel: str) -> str:
    """The key a channel's consent is stored under: a normalised phone, or 'email:' plus the address."""
    if channel == "email":
        address = (row.get("email") or "").strip().lower()
        return f"email:{address}" if address else ""
    return consent_mod.normalise_phone(row.get("phone") or "", "1")


def _parse(raw: str) -> dict:
    """Evidence written by this form is JSON. Older records hold plain text: keep it as words only,
    with no obtained_by, so it is never read as documented consent."""
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {"words": str(raw)}
    except (ValueError, TypeError):
        return {"words": str(raw or "")}


def _evidence(words: str, obtained_by: str, scope: str, channel: str, action: str) -> str:
    return json.dumps({"words": words, "obtained_by": obtained_by, "scope": scope,
                       "channel": channel, "action": action,
                       "documented_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                      ensure_ascii=False)


async def record(state, consumer_id: str, *, channel: str, action: str, obtained_by: str,
                 documented_by: str, source: str = "", words: str = "", scope: str = "") -> str:
    """Store one channel's consent, revocation or STOP. Returns the new status."""
    if channel not in CHANNELS:
        raise ConsentFormError("choose a channel: sms, call, whatsapp or email")
    if action not in ACTIONS:
        raise ConsentFormError("choose an action: grant, revoke or stop")
    if not (documented_by or "").strip():
        raise ConsentFormError("name the person who documents this consent")
    row = await _consumer(state, consumer_id)
    if row.get("import_status") == C.TEST_RECORD:
        raise ConsentFormError("test entries do not take consents")
    key = _contact_key(row, channel)
    if not key:
        raise ConsentFormError("this consumer has no number or address for that channel")
    words = (words or "").strip()
    if action == "grant":
        if not (obtained_by or "").strip():
            raise ConsentFormError("name the person who obtained the yes")
        if source not in SOURCES:
            raise ConsentFormError("say how the yes was given: " + ", ".join(SOURCES))
        if len(words) < 3:
            raise ConsentFormError("write down the exact words the person used")
        if not (scope or "").strip():
            raise ConsentFormError("say what the yes covers (scope)")
        status = "granted"
    else:
        status = "revoked" if action == "revoke" else "stop"
        source = source if source in SOURCES else "otro"
    await state.add_consent(phone=key, channel=channel, status=status, source=source,
                            evidence=_evidence(words, (obtained_by or "").strip(), (scope or "").strip(), channel, action),
                            recorded_by=documented_by.strip())
    if action == "stop" and channel in ("sms", "whatsapp"):
        await state.block_phone(consent_mod.normalise_phone(row.get("phone") or "", "1"), reason="opted_out", source="stop")
        from sellbird import nurture
        if await nurture._track(state, consumer_id):
            await nurture.record(state, consumer_id, "stop_received", by=documented_by.strip(), detail="STOP")
    return STATUS_AUTHORISED if action == "grant" else STATUS_NOT_AUTHORISED


async def latest(state, row: dict, channel: str) -> dict | None:
    key = _contact_key(row, channel)
    if not key:
        return None
    if channel == "email":
        async with state._connect() as db:
            db.row_factory = C._row_factory
            async with db.execute("SELECT * FROM consents WHERE phone = ? AND channel = ? "
                                  "ORDER BY created_at DESC, rowid DESC LIMIT 1", (key, channel)) as cur:
                found = await cur.fetchone()
        return dict(found) if found else None
    return await state.current_consent(key, channel)


async def status(state, row: dict, channel: str) -> dict:
    """One channel for one consumer: the answer, and the evidence behind it when it exists."""
    has_contact = bool(_contact_key(row, channel))
    rec = await latest(state, row, channel)
    if rec is None:
        label = STATUS_PENDING if has_contact else STATUS_NO_CONTACT
        return {"channel": channel, "status": label, "label": STATUS_LABEL[label], "evidence": None}
    evidence = _parse(rec.get("evidence"))
    if rec["status"] == "granted":
        documented = bool(evidence.get("words")) and bool(evidence.get("obtained_by"))
        label = STATUS_AUTHORISED if documented else STATUS_PENDING
    else:
        label = STATUS_NOT_AUTHORISED
    return {"channel": channel, "status": label, "label": STATUS_LABEL[label],
            "evidence": {"status": rec["status"], "source": rec.get("source", ""), "date": rec.get("created_at", ""),
                         "documented_by": rec.get("recorded_by", ""), "obtained_by": evidence.get("obtained_by", ""),
                         "scope": evidence.get("scope", ""), "words": evidence.get("words", "")}}


async def sms_documented(state, row: dict) -> bool:
    """The only test for enrolment in texts: a documented, valid SMS yes."""
    s = await status(state, row, "sms")
    return s["status"] == STATUS_AUTHORISED


async def history(state, consumer_id: str) -> list[dict]:
    row = await _consumer(state, consumer_id)
    out = []
    for channel in CHANNELS:
        key = _contact_key(row, channel)
        if not key:
            continue
        async with state._connect() as db:
            db.row_factory = C._row_factory
            async with db.execute("SELECT channel, status, source, evidence, recorded_by, created_at FROM consents "
                                  "WHERE phone = ? AND channel = ? ORDER BY created_at, rowid", (key, channel)) as cur:
                for r in await cur.fetchall():
                    ev = _parse(r["evidence"])
                    out.append({"channel": r["channel"], "status": r["status"], "source": r["source"],
                                "documented_by": r["recorded_by"], "obtained_by": ev.get("obtained_by", ""),
                                "scope": ev.get("scope", ""), "words": ev.get("words", ""), "date": r["created_at"]})
    return out


async def summary(state, consumer_id: str) -> dict:
    row = await _consumer(state, consumer_id)
    return {"channels": [await status(state, row, ch) for ch in CHANNELS], "history": await history(state, consumer_id)}


async def _consumer(state, consumer_id: str) -> dict:
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute("SELECT * FROM consumers WHERE id = ?", (consumer_id,)) as cur:
            row = await cur.fetchone()
    if row is None:
        raise ConsentFormError("there is no such consumer")
    return dict(row)
