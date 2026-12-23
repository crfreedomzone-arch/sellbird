"""Consent evidence per consumer and channel. Read-only: decides nothing, changes nothing.

Three answers, never mixed:
- documented: a stored record says the person agreed, for this number and channel.
- insufficient: there is contact data (a number or an address) but no stored record of
  agreement. Being in an imported list is not agreement.
- absent: there is no contact data for this channel at all.

A channel Sellbird has no sending path for (WhatsApp) is always blocked. Nothing here is
inferred from a name, a list, a source file or a date: only a stored consent record counts.
"""

from __future__ import annotations

from sellbird import consent as consent_mod
from sellbird import consumers as C

CHANNELS = ("sms", "call", "whatsapp", "email")
DOCUMENTED, INSUFFICIENT, ABSENT, BLOCKED_NO_CHANNEL = (
    "documentado", "evidencia_insuficiente", "ausencia_de_evidencia", "bloqueado_sin_canal")


async def channel_status(state, row: dict, channel: str) -> dict:
    """One consumer, one channel: status, and the evidence behind it when it exists."""
    if channel == "whatsapp":
        return {"status": BLOCKED_NO_CHANNEL, "source": "", "date": "", "scope": "", "text": ""}
    if channel in ("sms", "call"):
        phone = consent_mod.normalise_phone(row.get("phone") or "", "1")
        if not phone:
            return {"status": ABSENT, "source": "", "date": "", "scope": "", "text": ""}
        rec = await state.current_consent(phone, channel)
        if rec and rec.get("status") == "granted":
            return {"status": DOCUMENTED, "source": rec.get("source", ""), "date": rec.get("created_at", ""),
                    "scope": channel, "text": rec.get("evidence", "")}
        if rec:  # a stored refusal or withdrawal is not agreement either
            return {"status": INSUFFICIENT, "source": rec.get("source", ""), "date": rec.get("created_at", ""),
                    "scope": channel, "text": rec.get("evidence", "")}
        return {"status": INSUFFICIENT, "source": row.get("source_file", ""), "date": row.get("source_date", ""),
                "scope": "", "text": ""}
    if channel == "email":
        if not (row.get("email") or "").strip():
            return {"status": ABSENT, "source": "", "date": "", "scope": "", "text": ""}
        return {"status": INSUFFICIENT, "source": row.get("source_file", ""), "date": row.get("source_date", ""),
                "scope": "", "text": ""}
    raise ValueError(f"unknown channel {channel!r}")


async def report(state, *, include_test: bool = False) -> dict:
    """Counts per channel, and the per-consumer detail for the internal file."""
    rows = await _all(state)
    counts = {ch: {DOCUMENTED: 0, INSUFFICIENT: 0, ABSENT: 0, BLOCKED_NO_CHANNEL: 0} for ch in CHANNELS}
    detail = []
    for row in rows:
        if row.get("import_status") == C.TEST_RECORD and not include_test:
            continue
        entry = {"consumer_id": row["id"], "source_file": row.get("source_file", ""), "source_row": row.get("source_row")}
        for ch in CHANNELS:
            st = await channel_status(state, row, ch)
            counts[ch][st["status"]] += 1
            entry[ch] = st
        detail.append(entry)
    return {"counts": counts, "detail": detail, "total": len(detail)}


async def _all(state) -> list[dict]:
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute("SELECT * FROM consumers") as cur:
            return await cur.fetchall()
