"""Lead nurturing: a value-first sequence, a human approves every step. Sends nothing.

What this module does:
* enrols a consumer only with a stored yes to texts (consent.check);
* proposes the next step, never sends it: a person approves it;
* records what people confirm and what the provider reports (no "read" for SMS);
* suggests a call when a signal is present, as a suggestion for the agent only.

Stops: do-not-contact, STOP, three unanswered steps (then paused), and a sixth
step that a person has not authorised for that lead.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import aiosqlite

from sellbird import consent as consent_mod
from sellbird import consumers as C
from sellbird import sms_templates

STEPS = {
    1: "despertar curiosidad",
    2: "información útil",
    3: "educación sobre una necesidad",
    4: "confianza",
    5: "invitación a conversar",
    6: "cierre (solo con autorización por lead)",
}
MAX_UNANSWERED = 3
MIN_GAP = timedelta(days=7)
EVENT_KINDS = (
    "enrolled", "step_proposed", "step_approved", "step_rejected", "paused",
    "sent", "delivery_confirmed", "delivery_error", "reply_received", "stop_received",
    "interest_recorded", "info_requested", "call_requested", "call_scheduled", "call_done",
    "sale_recorded", "closing_authorised",
)
INTEREST_TOPICS = ("NOT_IDENTIFIED", "ACA", "MEDICARE_ADVANTAGE", "MEDICARE_SUPPLEMENT",
                   "SUPPLEMENTAL", "LIFE", "NO_INTEREST", "OTHER")
CALL_STATUSES = ("none", "requested", "scheduled", "done")
# Words that suggest a call. Only a suggestion: a person confirms, nothing changes by itself.
CALL_SIGNALS = {
    "precio": ("precio", "cuánto cuesta", "cuanto cuesta", "cuánto es", "cuanto es"),
    "informacion_personalizada": ("mi caso", "mi situación", "para mí", "para mi"),
    "pregunta_si_califica": ("califico", "califica", "puedo calificar"),
    "interes": ("me interesa", "quiero saber", "quisiera"),
    "pide_agente": ("hablar con", "llamar", "llámenme", "llamenme", "agente"),
}


SIGNAL_TEXT = {
    "precio": "pregunta por precio", "informacion_personalizada": "pide información personal",
    "pregunta_si_califica": "pregunta si califica", "interes": "manifiesta interés",
    "pide_agente": "pide hablar con un agente",
}


class NurtureError(ValueError):
    """The request breaks a rule; nothing is recorded."""


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def suggest_call_signals(text: str) -> list[str]:
    """Signals a reply may show. A suggestion for a person to confirm, never a state change."""
    low = (text or "").lower()
    return [name for name, words in CALL_SIGNALS.items() if any(w in low for w in words)]


def recommended_action(track: dict, consumer: dict, signals: list[str]) -> str:
    """One line for the agent. Never executed."""
    if consumer.get("do_not_contact") or track.get("status") == "stopped":
        return "No contactar: pidió no recibir más mensajes."
    if consumer.get("call_status") == "requested":
        return "Agendar llamada con una persona (requiere un sí de llamada guardado)."
    if signals:
        names = ", ".join(SIGNAL_TEXT.get(x, x) for x in signals)
        return "Sugerencia: pasar a llamada (señales: " + names + "). Decide el agente."
    if track.get("status") == "paused" or int(track.get("unanswered") or 0) >= MAX_UNANSWERED:
        return "Pausar: sin respuesta tras tres pasos. Revisar antes de cualquier contacto."
    return "Esperar: no hay señal de llamada. Revisar la propuesta del siguiente paso."


async def _consumer(state, consumer_id: str) -> dict:
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute("SELECT * FROM consumers WHERE id = ?", (consumer_id,)) as cur:
            row = await cur.fetchone()
    if row is None:
        raise NurtureError("no such record")
    return row


async def _track(state, consumer_id: str) -> dict | None:
    async with state._connect() as db:
        async with db.execute("SELECT * FROM nurture_tracks WHERE consumer_id = ?", (consumer_id,)) as cur:
            cols = [c[0] for c in cur.description]
            row = await cur.fetchone()
    return dict(zip(cols, row)) if row else None


async def _event(state, consumer_id: str, kind: str, *, step: int = 0, topic: str = "",
                 by: str = "", detail: str = "") -> None:
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO nurture_events (id, consumer_id, kind, step, topic, by_name, detail, at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, consumer_id, kind, step, topic, by, detail, _now().isoformat()))
        await db.commit()


async def _may_text(state, config, row: dict) -> consent_mod.Decision:
    return await consent_mod.check(state, config, channel="sms", phone=row.get("phone") or "")


async def enroll(state, config, consumer_id: str, *, by: str) -> None:
    """Start a sequence. Needs a documented, valid SMS yes (see consent_form) and a segment A, B or C."""
    if not (by or "").strip():
        raise NurtureError("name the person who starts the sequence")
    row = await _consumer(state, consumer_id)
    if int(row.get("do_not_contact") or 0):
        raise NurtureError("this lead asked not to be contacted")
    if row.get("import_status") == C.TEST_RECORD:
        raise NurtureError("test entries are not enrolled")
    segment = C.commercial_segment(row, list(config.icp.licensed_states))
    if segment not in ("A", "B", "C"):
        raise NurtureError(f"not enrolled: segment is {segment}")
    from sellbird import consent_form
    if not await consent_form.sms_documented(state, row):
        raise NurtureError("no documented SMS yes: record it in the consent form first")
    decision = await _may_text(state, config, row)
    if not decision.allowed and decision.code != consent_mod.QUIET_HOURS:
        raise NurtureError(f"not enrolled: {decision.reason}")
    if await _track(state, consumer_id):
        raise NurtureError("already enrolled")
    now = _now().isoformat()
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO nurture_tracks (consumer_id, segment, stage, status, unanswered,
               last_step_at, last_content_id, created_at, updated_at) VALUES (?,?,0,'active',0,'','',?,?)""",
            (consumer_id, segment, now, now))
        await db.commit()
    await _event(state, consumer_id, "enrolled", by=by.strip(), detail=f"segment {segment}")


async def propose_next(state, config, consumer_id: str) -> dict:
    """The next step, if it may be proposed. Records a proposal; sends nothing."""
    row = await _consumer(state, consumer_id)
    track = await _track(state, consumer_id)
    if track is None:
        raise NurtureError("not enrolled")
    if track["status"] == "stopped":
        return {"status": "stopped"}
    if track["status"] == "completed":
        return {"status": "completed"}
    if track["status"] == "paused" or int(track["unanswered"]) >= MAX_UNANSWERED:
        if track["status"] != "paused":
            await _set_status(state, consumer_id, "paused")
            await _event(state, consumer_id, "paused", detail="three steps without a reply")
        return {"status": "paused", "reason": "sin respuesta tras tres pasos"}
    if int(row.get("do_not_contact") or 0):
        return {"status": "blocked", "reason": "do not contact"}
    decision = await _may_text(state, config, row)
    if not decision.allowed and decision.code != consent_mod.QUIET_HOURS:
        return {"status": "blocked", "reason": decision.reason}
    if track["last_step_at"]:
        due = datetime.fromisoformat(track["last_step_at"]) + MIN_GAP
        if _now() < due:
            return {"status": "waiting", "next_at": due.isoformat()}
    step = int(track["stage"]) + 1
    if step > 6:
        await _set_status(state, consumer_id, "completed")
        return {"status": "completed"}
    if step == 6 and not await _closing_authorised(state, consumer_id):
        return {"status": "needs_authorisation", "reason": "el paso 6 requiere autorización de la persona para este lead"}
    segment = C.commercial_segment(row, list(config.icp.licensed_states))
    content = await _approved_content(state, segment, step)
    if content is None:
        return {"status": "no_approved_content", "step": step, "segment": segment,
                "reason": "no hay texto aprobado para este paso"}
    await _event(state, consumer_id, "step_proposed", step=step, topic=content["topic"])
    return {"status": "proposed", "step": step, "topic": content["topic"],
            "template_id": content["id"], "text": content["body"]}


async def _closing_authorised(state, consumer_id: str) -> bool:
    async with state._connect() as db:
        async with db.execute(
                """SELECT kind FROM nurture_events WHERE consumer_id = ? AND kind IN
                   ('closing_authorised','step_rejected') ORDER BY at DESC, rowid DESC LIMIT 1""",
                (consumer_id,)) as cur:
            row = await cur.fetchone()
    return bool(row and row[0] == "closing_authorised")


async def _approved_content(state, segment: str, step: int) -> dict | None:
    async with state._connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
                """SELECT id, body, topic FROM sms_templates WHERE segment = ? AND step = ?
                   AND status = 'approved' ORDER BY reviewed_at DESC LIMIT 1""",
                (segment, step)) as cur:
            found = await cur.fetchone()
    if found is None:
        return None
    if not await sms_templates.usable(state, found["id"]):
        return None
    return {"id": found["id"], "body": found["body"], "topic": found["topic"]}


async def _set_status(state, consumer_id: str, status: str) -> None:
    async with state._connect() as db:
        await db.execute("UPDATE nurture_tracks SET status = ?, updated_at = ? WHERE consumer_id = ?",
                         (status, _now().isoformat(), consumer_id))
        await db.commit()


async def approve_step(state, consumer_id: str, step: int, *, approver: str) -> None:
    """A person approves the proposed step. Advances the stage; sends nothing."""
    if not (approver or "").strip():
        raise NurtureError("name the person approving the step")
    await _no_follow_up(state, consumer_id)
    async with state._connect() as db:
        async with db.execute(
                """SELECT kind, step FROM nurture_events WHERE consumer_id = ?
                   AND kind IN ('step_proposed','step_approved','step_rejected') ORDER BY at DESC, rowid DESC LIMIT 1""",
                (consumer_id,)) as cur:
            last = await cur.fetchone()
    if last is None or last[0] != "step_proposed" or int(last[1]) != int(step):
        raise NurtureError("there is no open proposal for this step")
    now = _now().isoformat()
    async with state._connect() as db:
        await db.execute(
            """UPDATE nurture_tracks SET stage = ?, unanswered = unanswered + 1, last_step_at = ?,
               updated_at = ? WHERE consumer_id = ?""", (int(step), now, now, consumer_id))
        await db.commit()
    await _event(state, consumer_id, "step_approved", step=int(step), by=approver.strip())


async def reject_step(state, consumer_id: str, step: int, *, by: str) -> None:
    if not (by or "").strip():
        raise NurtureError("name the person rejecting the step")
    await _event(state, consumer_id, "step_rejected", step=int(step), by=by.strip())


async def authorise_closing(state, consumer_id: str, *, by: str) -> None:
    if not (by or "").strip():
        raise NurtureError("name the person authorising the closing step")
    await _event(state, consumer_id, "closing_authorised", step=6, by=by.strip())


async def record(state, consumer_id: str, kind: str, *, by: str, detail: str = "", topic: str = "") -> None:
    """Record what a person confirmed or the provider reported."""
    if kind not in EVENT_KINDS:
        raise NurtureError(f"kind must be one of {', '.join(EVENT_KINDS)}")
    if kind in ("sent", "delivery_confirmed", "delivery_error"):
        raise NurtureError("sending and delivery come from the messaging pipeline, not from a manual record")
    if not (by or "").strip():
        raise NurtureError("name the person who records it")
    await _consumer(state, consumer_id)
    track = await _track(state, consumer_id)
    if kind in CALL_FOLLOW_UP:
        await _no_follow_up(state, consumer_id)
    if kind == "reply_received" and track:
        await _reset_unanswered(state, consumer_id)
    if kind == "stop_received":
        await _set_status(state, consumer_id, "stopped")
    await _event(state, consumer_id, kind, by=by.strip(), detail=detail, topic=topic)


CALL_FOLLOW_UP = ("call_requested", "call_scheduled")


async def _no_follow_up(state, consumer_id: str) -> None:
    """STOP and do-not-contact stop every follow-up, including one already proposed."""
    track = await _track(state, consumer_id)
    row = await _consumer(state, consumer_id)
    if (track and track["status"] == "stopped") or int(row.get("do_not_contact") or 0):
        raise NurtureError("no follow-up: this lead said STOP or asked not to be contacted")


async def _reset_unanswered(state, consumer_id: str) -> None:
    async with state._connect() as db:
        await db.execute("UPDATE nurture_tracks SET unanswered = 0, updated_at = ? WHERE consumer_id = ?",
                         (_now().isoformat(), consumer_id))
        await db.commit()


async def overview(state, config) -> dict:
    """Read-only list for the console. No phone numbers. Signals come from the last recorded reply."""
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute(
                """SELECT t.*, c.full_name, c.do_not_contact, c.interest_topic, c.call_status
                   FROM nurture_tracks t JOIN consumers c ON c.id = t.consumer_id
                   ORDER BY c.full_name, t.consumer_id""") as cur:
            tracks = await cur.fetchall()
        async with db.execute("SELECT kind, COUNT(*) AS n FROM nurture_events GROUP BY kind") as cur:
            counts = {r["kind"]: r["n"] for r in await cur.fetchall()}
        async with db.execute(
                """SELECT consumer_id, kind, at, detail FROM nurture_events
                   WHERE kind IN ('reply_received','step_approved') ORDER BY at DESC, rowid DESC""") as cur:
            events = await cur.fetchall()
    last_reply: dict[str, dict] = {}
    last_step: dict[str, str] = {}
    for e in events:
        if e["kind"] == "reply_received" and e["consumer_id"] not in last_reply:
            last_reply[e["consumer_id"]] = {"at": e["at"], "text": e["detail"]}
    rows = []
    for t in tracks:
        reply = last_reply.get(t["consumer_id"])
        signals = suggest_call_signals(reply["text"]) if reply else []
        rows.append({
            "consumer_id": t["consumer_id"], "name": t["full_name"], "segment": t["segment"],
            "stage": t["stage"], "status": t["status"], "unanswered": t["unanswered"],
            "last_step_at": t["last_step_at"],
            "last_reply_at": reply["at"] if reply else "",
            "interest_topic": t["interest_topic"], "call_status": t["call_status"],
            "signals": signals,
            "recommendation": recommended_action(dict(t), dict(t), signals),
        })
    return {"tracks": rows, "event_counts": counts,
            "steps": STEPS, "max_unanswered": MAX_UNANSWERED, "min_gap_days": MIN_GAP.days}
