"""The dashboard's CRM routes: people, segments, SMS campaigns, the approval
queue, message history, tasks and appointments, and indicators.

Everything here runs on the business-facing data the consumer CRM already
keeps (sellbird.consumers, sellbird.campaigns). Nothing here sends a message,
connects a provider or imports a file. There is no send route: a campaign
can be approved here, and sending stays in the CLI, where no provider is
connected, so it is refused.

Every route requires the user's own token (request.state.principal ==
"user"). The coding agent is refused, and none of these routes is on its
allowlist (sellbird.agent_policy).

Tasks and appointments are stored as consumer activities, with the due time
written at the start of the note ("due 2027-01-10 14:00 | call back"). A task
is marked done by a second activity that names the first. Nothing is edited
or deleted, so the history stays complete.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from sellbird import campaigns, consumers, nurture, sms_templates

router = APIRouter()

TASK_KINDS = ("task", "appointment")
DUE_RE = re.compile(r"^due (\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?) \| (.*)$", re.S)
DONE_PREFIX = "done "


def _refuse(message: str, code: int = 400):
    return JSONResponse({"success": False, "message": message}, status_code=code)


def _only_user(request: Request):
    if getattr(request.state, "principal", "") != "user":
        return _refuse("The CRM is for you, not for the coding agent.", 403)
    return None


def _state():
    from sellbird.dashboard import _state as dashboard_state
    return dashboard_state()


def _config():
    from sellbird.config import load_config
    from sellbird.workspace_home import _HOME
    home = _HOME.get()
    if home is not None and home.config_file is not None:
        return load_config(str(home.config_file))
    return load_config()


async def _rows(state, sql: str, args=()) -> list[dict]:
    async with state._connect() as db:
        db.row_factory = consumers._row_factory
        async with db.execute(sql, args) as cur:
            return await cur.fetchall()


def _status(row: dict, licensed: list[str]) -> str:
    return consumers.classify(row, licensed)


def _parse_due(note: str) -> tuple[str, str]:
    match = DUE_RE.match(note or "")
    if not match:
        return "", note or ""
    return match.group(1), match.group(2)


# ── Overview and indicators ──────────────────────────────────────────

@router.get("/api/crm/overview")
async def crm_overview(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    licensed = list(config.icp.licensed_states)
    counts = await consumers.pipeline_counts(state, config)
    camp = await _rows(state, "SELECT status, COUNT(*) AS n FROM sms_campaigns GROUP BY status")
    msgs = await _rows(state, "SELECT direction, kind, COUNT(*) AS n FROM sms_messages GROUP BY direction, kind")
    tasks = await _tasks(state, config)
    open_tasks = [t for t in tasks if not t["done"] and t["kind"] == "task"]
    today = datetime.now().strftime("%Y-%m-%d")
    upcoming = [t for t in tasks if not t["done"] and t["kind"] == "appointment" and t["due"][:10] >= today]
    suppressed = await _rows(state, "SELECT COUNT(*) AS n FROM sms_suppressions")
    return {
        "records": counts["records"],
        "by_status": counts["by_status"],
        "stages": counts["stages"],
        "interest": counts["interest"],
        "campaigns_by_status": {r["status"]: r["n"] for r in camp},
        "messages": [{"direction": r["direction"], "kind": r["kind"], "n": r["n"]} for r in msgs],
        "suppressed_numbers": suppressed[0]["n"] if suppressed else 0,
        "open_tasks": len(open_tasks),
        "upcoming_appointments": len(upcoming),
        "licensed_states": licensed,
    }


# ── Contacts ─────────────────────────────────────────────────────────

@router.get("/api/crm/contacts")
async def crm_contacts(request: Request, q: str = "", line: str = "", relation: str = "",
                       status: str = "", segment: str = "", source: str = "", limit: int = 200):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    licensed = list(config.icp.licensed_states)
    # Test entries are kept apart: not listed, not counted (see consumers.TEST_RECORD).
    sql, args = "SELECT * FROM consumers WHERE import_status != ?", [consumers.TEST_RECORD]
    if q.strip():
        # Names match as typed; a phone matches by its digits, so "(972) 955" finds "9729556812".
        digits = "".join(ch for ch in q if ch.isdigit())
        sql += " AND (full_name LIKE ? OR phone LIKE ? OR email LIKE ?)"
        like = f"%{q.strip()}%"
        args += [like, f"%{digits}%" if digits else like, like]
    if source:
        sql += " AND source_file = ?"
        args.append(source)
    if line:
        sql += " AND interest_line = ?"
        args.append(line)
    if relation:
        sql += " AND relation = ?"
        args.append(relation)
    sql += " ORDER BY full_name, id"
    out = []
    for row in await _rows(state, sql, tuple(args)):
        row_status = _status(row, licensed)
        if status and row_status != status:
            continue
        row_segment = consumers.commercial_segment(row, licensed)
        if segment and row_segment != segment:
            continue
        out.append({
            "id": row["id"], "full_name": row["full_name"], "phone": row["phone"],
            "segment": row_segment, "coverage_status": row["coverage_status"],
            "need_identified": row["need_identified"],
            "email": row["email"], "state": row["state_verified"],
            "interest_line": row["interest_line"], "relation": row["relation"],
            "status": row_status, "do_not_contact": bool(row["do_not_contact"]),
            "possible_duplicate_of": row["possible_duplicate_of"],
            "source_file": row["source_file"], "source_ref": row["source_ref"],
        })
        if len(out) >= max(1, min(limit, 1000)):
            break
    return {"contacts": out, "total_shown": len(out)}


@router.get("/api/crm/commercial")
async def crm_commercial(request: Request):
    """Segment counts, distinct people against duplicate records, and template status.
    Counts only: no names, no phone numbers."""
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    licensed = list(config.icp.licensed_states)
    rows = await _rows(state, "SELECT * FROM consumers WHERE import_status != ?", (consumers.TEST_RECORD,))
    by_segment: dict[str, int] = {}
    for row in rows:
        key = consumers.commercial_segment(row, licensed)
        by_segment[key] = by_segment.get(key, 0) + 1
    total = len(rows)
    people = consumers.unique_people(rows)
    templates = await sms_templates.list_templates(state)
    by_template_status: dict[str, int] = {}
    for t in templates:
        by_template_status[t["status"]] = by_template_status.get(t["status"], 0) + 1
    return {
        "licensed_states_configured": bool([s for s in licensed if str(s).strip()]),
        "records": total,
        "distinct_people": people,
        "duplicate_records": total - people,
        "segments": by_segment,
        "by_coverage": _count_by(rows, "coverage_status"),
        "by_need": _count_by(rows, "need_identified"),
        "work_views": consumers.work_views(rows, licensed),
        "templates": {"total": len(templates), "by_status": by_template_status,
                      "blocked_segments": dict(sms_templates.BLOCKS)},
    }


def _count_by(rows: list[dict], field: str) -> dict:
    out: dict[str, int] = {}
    for row in rows:
        key = row.get(field) or ""
        out[key] = out.get(key, 0) + 1
    return out


@router.get("/api/crm/templates")
async def crm_templates(request: Request, segment: str = ""):
    """The template library, read-only here. Text is shown; nothing is sent."""
    if (refused := _only_user(request)) is not None:
        return refused
    state = _state()
    return {"templates": await sms_templates.list_templates(state, segment or None)}


@router.get("/api/crm/contacts/{consumer_id}")
async def crm_contact(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    try:
        card = await consumers.ficha(state, consumer_id)
    except consumers.ConsumerError:
        return _refuse("There is no such contact.", 404)
    record = card["record"]
    card["status"] = _status(record, list(config.icp.licensed_states))
    card["segment"] = consumers.commercial_segment(record, list(config.icp.licensed_states))
    card["tasks"] = [t for t in await _tasks(state, config) if t["consumer_id"] == consumer_id]
    # Last real interaction: a message, a logged activity or a nurture reply. Proposals are not contact.
    last = await _rows(state, """
        SELECT MAX(at) AS last FROM (
          SELECT created_at AS at FROM consumer_activities WHERE consumer_id = ?
          UNION ALL SELECT at FROM nurture_events WHERE consumer_id = ? AND kind IN ('reply_received','stop_received')
          UNION ALL SELECT created_at FROM sms_messages WHERE recipient_id = ?
        )""", (consumer_id, consumer_id, consumer_id))
    card["last_contact"] = (last[0]["last"] if last else None) or None
    card["campaigns"] = await _rows(state, """
        SELECT c.id, c.name, c.line, c.status, r.decision, r.reason, r.send_status
        FROM campaign_recipients r JOIN sms_campaigns c ON c.id = r.campaign_id
        WHERE r.consumer_id = ? ORDER BY c.created_at""", (consumer_id,))
    card["messages"] = await _rows(state, """
        SELECT m.id, m.direction, m.kind, m.body, m.created_at, c.name AS campaign_name
        FROM sms_messages m LEFT JOIN sms_campaigns c ON c.id = m.campaign_id
        WHERE m.recipient_id = ? OR m.phone = ? ORDER BY m.created_at""",
        (consumer_id, record.get("phone") or "\u0000"))
    return card


@router.post("/api/crm/contacts/{consumer_id}/stage")
async def crm_set_stage(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.move_stage(_state(), _config(), consumer_id, str(body.get("line", "")),
                                   str(body.get("stage", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/interest")
async def crm_set_interest(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_interest(_state(), _config(), consumer_id, str(body.get("line", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/coverage")
async def crm_set_coverage(request: Request, consumer_id: str):
    """Record the coverage a person confirmed. The person who records it must be named."""
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_coverage(_state(), consumer_id, str(body.get("status", "")),
                                     by=str(body.get("by", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/need")
async def crm_set_need(request: Request, consumer_id: str):
    """Record the need a person identified. The person who records it must be named."""
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_need(_state(), consumer_id, str(body.get("need", "")),
                                 by=str(body.get("by", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/interest-topic")
async def crm_set_interest_topic(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_interest_topic(_state(), consumer_id, str(body.get("topic", "")), by=str(body.get("by", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/call-status")
async def crm_set_call_status(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_call_status(_state(), consumer_id, str(body.get("status", "")), by=str(body.get("by", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.get("/api/crm/nurture")
async def crm_nurture(request: Request):
    """Nurturing list: stage, last reply, interest, call status and a suggestion. Nothing is sent."""
    if (refused := _only_user(request)) is not None:
        return refused
    return await nurture.overview(_state(), _config())


@router.post("/api/crm/nurture/{consumer_id}/enroll")
async def crm_nurture_enroll(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await nurture.enroll(_state(), _config(), consumer_id, by=str(body.get("by", "")))
    except nurture.NurtureError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/nurture/{consumer_id}/propose")
async def crm_nurture_propose(request: Request, consumer_id: str):
    """Proposes the next step for a person to approve. Sends nothing."""
    if (refused := _only_user(request)) is not None:
        return refused
    try:
        result = await nurture.propose_next(_state(), _config(), consumer_id)
    except nurture.NurtureError as exc:
        return _refuse(str(exc))
    return {"success": True, **result}


@router.post("/api/crm/nurture/{consumer_id}/approve")
async def crm_nurture_approve(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await nurture.approve_step(_state(), consumer_id, int(body.get("step", 0)), approver=str(body.get("by", "")))
    except (nurture.NurtureError, ValueError) as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/nurture/{consumer_id}/event")
async def crm_nurture_event(request: Request, consumer_id: str):
    """Records what a person confirmed. Sending and delivery are refused here."""
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await nurture.record(_state(), consumer_id, str(body.get("kind", "")), by=str(body.get("by", "")),
                             detail=str(body.get("detail", "")), topic=str(body.get("topic", "")))
    except nurture.NurtureError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/nurture/{consumer_id}/authorise-closing")
async def crm_nurture_closing(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await nurture.authorise_closing(_state(), consumer_id, by=str(body.get("by", "")))
    except nurture.NurtureError as exc:
        return _refuse(str(exc))
    return {"success": True}


@router.post("/api/crm/contacts/{consumer_id}/relation")
async def crm_set_relation(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        await consumers.set_relation(_state(), consumer_id, str(body.get("relation", "")))
    except consumers.ConsumerError as exc:
        return _refuse(str(exc))
    return {"success": True}


# ── Segments ─────────────────────────────────────────────────────────

@router.get("/api/crm/segments")
async def crm_segments(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    licensed = list(config.icp.licensed_states)
    rows = await _rows(state, "SELECT * FROM consumers WHERE import_status != ?", (consumers.TEST_RECORD,))
    by_line: dict[str, dict] = {}
    for key in list(config.icp.lines) + [consumers.UNKNOWN_INTEREST]:
        by_line[key] = {"line": key, "total": 0, "by_status": {}, "by_relation": {}, "by_state": {}}
    for row in rows:
        line = row.get("interest_line") or consumers.UNKNOWN_INTEREST
        seg = by_line.setdefault(line, {"line": line, "total": 0, "by_status": {}, "by_relation": {}, "by_state": {}})
        st = _status(row, licensed)
        seg["total"] += 1
        seg["by_status"][st] = seg["by_status"].get(st, 0) + 1
        seg["by_relation"][row.get("relation") or "unknown"] = seg["by_relation"].get(row.get("relation") or "unknown", 0) + 1
        state_key = (row.get("state_verified") or "").upper() or "unverified"
        seg["by_state"][state_key] = seg["by_state"].get(state_key, 0) + 1
    return {"segments": list(by_line.values()), "licensed_states": licensed}


# ── SMS campaigns ────────────────────────────────────────────────────

async def _campaign_summary(state, campaign_id: str) -> dict:
    rows = await _rows(state, "SELECT * FROM sms_campaigns WHERE id = ?", (campaign_id,))
    if not rows:
        raise campaigns.CampaignError("There is no such campaign.")
    camp = rows[0]
    counts = await _rows(state, """SELECT decision, COUNT(*) AS n FROM campaign_recipients
        WHERE campaign_id = ? GROUP BY decision""", (campaign_id,))
    camp["decisions"] = {r["decision"]: r["n"] for r in counts}
    return camp


@router.get("/api/crm/campaigns")
async def crm_campaigns(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    state = _state()
    rows = await _rows(state, "SELECT * FROM sms_campaigns ORDER BY created_at DESC")
    out = []
    for camp in rows:
        out.append(await _campaign_summary(state, camp["id"]))
    return {"campaigns": out, "lines": list(_config().icp.lines)}


@router.post("/api/crm/campaigns")
async def crm_campaign_create(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    try:
        campaign_id = await campaigns.create(_state(), name=str(body.get("name", "")),
                                             line=str(body.get("line", "")),
                                             objective=str(body.get("objective", "")),
                                             config=_config(), body=str(body.get("body", "")),
                                             by=str(body.get("by") or "you"))
    except campaigns.CampaignError as exc:
        return _refuse(str(exc))
    return {"success": True, "id": campaign_id}


@router.get("/api/crm/campaigns/{campaign_id}")
async def crm_campaign(request: Request, campaign_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    try:
        camp = await _campaign_summary(state, campaign_id)
        preview = await campaigns.preview(state, campaign_id, config)
    except campaigns.CampaignError as exc:
        return _refuse(str(exc), 404)
    approvals = await _rows(state, "SELECT * FROM campaign_approvals WHERE campaign_id = ? ORDER BY created_at",
                            (campaign_id,))
    messages = await _rows(state, """SELECT id, direction, kind, phone, body, created_at FROM sms_messages
        WHERE campaign_id = ? ORDER BY created_at""", (campaign_id,))
    return {"campaign": camp, "preview": preview, "approvals": approvals, "messages": messages,
            "sending_available": False, "send_note": "No SMS provider is connected: nothing is sent."}


async def _campaign_action(request: Request, campaign_id: str, action: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    state, config = _state(), _config()
    by = str(body.get("by") or "").strip()
    reason = str(body.get("reason") or "")
    try:
        if action == "body":
            version = await campaigns.set_body(state, campaign_id, str(body.get("body", "")), by=by or "you")
            return {"success": True, "body_version": version}
        if action == "audience":
            result = await campaigns.prepare_audience(state, campaign_id, config)
            return {"success": True, "result": result}
        if action == "submit":
            result = await campaigns.submit(state, campaign_id, config, by=by or "you")
            return {"success": True, "result": result}
        if action == "review":
            return {"success": True, "message": await campaigns.review_recipients(state, campaign_id, by=by)}
        if action == "approve":
            return {"success": True, "approval_id": await campaigns.approve(state, campaign_id, by=by, reason=reason)}
        if action == "reject":
            await campaigns.reject(state, campaign_id, by=by, reason=reason)
            return {"success": True}
        if action == "cancel":
            await campaigns.cancel(state, campaign_id, by=by, reason=reason)
            return {"success": True}
    except campaigns.CampaignError as exc:
        return _refuse(str(exc))
    return _refuse("Unknown action.", 404)


@router.post("/api/crm/campaigns/{campaign_id}/body")
async def crm_campaign_body(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "body")


@router.post("/api/crm/campaigns/{campaign_id}/audience")
async def crm_campaign_audience(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "audience")


@router.post("/api/crm/campaigns/{campaign_id}/submit")
async def crm_campaign_submit(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "submit")


@router.post("/api/crm/campaigns/{campaign_id}/review")
async def crm_campaign_review(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "review")


@router.post("/api/crm/campaigns/{campaign_id}/approve")
async def crm_campaign_approve(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "approve")


@router.post("/api/crm/campaigns/{campaign_id}/reject")
async def crm_campaign_reject(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "reject")


@router.post("/api/crm/campaigns/{campaign_id}/cancel")
async def crm_campaign_cancel(request: Request, campaign_id: str):
    return await _campaign_action(request, campaign_id, "cancel")


# ── Approval queue ───────────────────────────────────────────────────

@router.get("/api/crm/approvals")
async def crm_approvals(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    state, config = _state(), _config()
    rows = await _rows(state, "SELECT id FROM sms_campaigns WHERE status = ? ORDER BY updated_at",
                       (campaigns.PENDING_APPROVAL,))
    queue = []
    for row in rows:
        preview = await campaigns.preview(state, row["id"], config)
        queue.append({"campaign_id": row["id"], "preview": preview,
                      "summary": await _campaign_summary(state, row["id"])})
    return {"queue": queue}


# ── Message history ──────────────────────────────────────────────────

@router.get("/api/crm/messages")
async def crm_messages(request: Request, limit: int = 200):
    if (refused := _only_user(request)) is not None:
        return refused
    state = _state()
    rows = await _rows(state, """SELECT m.id, m.direction, m.kind, m.phone, m.body, m.created_at,
        m.campaign_id, c.name AS campaign_name, m.recipient_id
        FROM sms_messages m LEFT JOIN sms_campaigns c ON c.id = m.campaign_id
        ORDER BY m.created_at DESC LIMIT ?""", (max(1, min(limit, 1000)),))
    suppressed = await _rows(state, "SELECT phone, reason, created_at FROM sms_suppressions ORDER BY created_at DESC")
    return {"messages": rows, "suppressed": suppressed}


# ── Interested prospects (replies that showed interest) ──────────────
# Reading and tracking only. Nothing here sends a text or calls anyone.

_MIGRATION_PENDING = ("La tabla de prospectos todavía no existe en esta base. Sellbird la crea al "
                      "arrancar, tras aplicar la migración v31.")


@router.get("/api/crm/prospects")
async def crm_prospects(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import interest
    try:
        rows = interest.list_prospects(_state().db_path)
    except sqlite3.OperationalError:
        return {"prospects": [], "pending_migration": True, "tracking_states": list(interest.TRACKING)}
    return {"prospects": rows, "pending_migration": False, "tracking_states": list(interest.TRACKING)}


@router.post("/api/crm/prospects/refresh")
async def crm_prospects_refresh(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import interest
    try:
        counts = interest.process_inbound(_state().db_path)
    except sqlite3.OperationalError:
        return _refuse(_MIGRATION_PENDING, 409)
    return {"success": True, "message": (f"Respuestas revisadas: {counts['seen']}. "
                                         f"Prospectos nuevos: {counts['new_prospects']}."), **counts}


@router.post("/api/crm/prospects/{prospect_id}/tracking")
async def crm_prospect_tracking(request: Request, prospect_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import interest
    body = await _body(request)
    try:
        interest.set_tracking(_state().db_path, prospect_id, str(body.get("status", "")),
                              by=str(body.get("by", "")))
    except ValueError as exc:
        return _refuse(str(exc))
    except sqlite3.OperationalError:
        return _refuse(_MIGRATION_PENDING, 409)
    return {"success": True}


# ── Tasks and appointments ───────────────────────────────────────────

async def _tasks(state, config) -> list[dict]:
    acts = await _rows(state, """SELECT id, consumer_id, line, kind, note, recorded_by, created_at
        FROM consumer_activities WHERE kind IN ('task', 'appointment', 'task_done') ORDER BY created_at, rowid""")
    done_ids = {a["note"][len(DONE_PREFIX):].strip() for a in acts if a["kind"] == "task_done"
                and a["note"].startswith(DONE_PREFIX)}
    names = {r["id"]: r["full_name"] for r in await _rows(state, "SELECT id, full_name FROM consumers")}
    out = []
    for a in acts:
        if a["kind"] not in TASK_KINDS:
            continue
        due, text = _parse_due(a["note"])
        out.append({"id": a["id"], "consumer_id": a["consumer_id"], "name": names.get(a["consumer_id"], ""),
                    "kind": a["kind"], "line": a["line"], "due": due, "text": text,
                    "done": a["id"] in done_ids, "created_at": a["created_at"]})
    return out


@router.get("/api/crm/tasks")
async def crm_tasks(request: Request):
    if (refused := _only_user(request)) is not None:
        return refused
    return {"tasks": await _tasks(_state(), _config())}


@router.post("/api/crm/contacts/{consumer_id}/tasks")
async def crm_add_task(request: Request, consumer_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    body = await _body(request)
    kind = str(body.get("kind") or "task")
    text = str(body.get("text") or "").strip()
    due = str(body.get("due") or "").strip()
    if kind not in TASK_KINDS:
        return _refuse("kind is 'task' or 'appointment'.")
    if not text:
        return _refuse("A task needs a description.")
    if due and not re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?", due):
        return _refuse("due is YYYY-MM-DD or YYYY-MM-DD HH:MM.")
    state = _state()
    try:
        await consumers.ficha(state, consumer_id)
    except consumers.ConsumerError:
        return _refuse("There is no such contact.", 404)
    note = f"due {due} | {text}" if due else f"due | {text}"
    await consumers.add_activity(state, consumer_id, kind, note=note, line=str(body.get("line") or ""))
    return {"success": True}


@router.post("/api/crm/tasks/{task_id}/done")
async def crm_task_done(request: Request, task_id: str):
    if (refused := _only_user(request)) is not None:
        return refused
    state = _state()
    rows = await _rows(state, "SELECT consumer_id FROM consumer_activities WHERE id = ? AND kind IN ('task','appointment')",
                       (task_id,))
    if not rows:
        return _refuse("There is no such task.", 404)
    await consumers.add_activity(state, rows[0]["consumer_id"], "task_done", note=f"{DONE_PREFIX}{task_id}")
    return {"success": True}


# ── Helpers ──────────────────────────────────────────────────────────

async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


@router.get("/api/crm/consent")
async def crm_consent(request: Request):
    """Consent evidence per channel, counts only. Detail is written to the internal file, not served."""
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import consent_report
    summary = await consent_report.report(_state())
    return {"total": summary["total"], "counts": summary["counts"],
            "rule": "Only a stored consent record counts as documented. Nothing is inferred."}


@router.get("/api/crm/panel")
async def crm_panel(request: Request):
    """Operating panel: counts only, no names or numbers."""
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import consent_report
    state = _state()
    rows = await _rows(state, "SELECT coverage_status, interest_topic, call_status FROM consumers WHERE import_status != ?",
                       (consumers.TEST_RECORD,))
    tasks = [t for t in await _tasks(state, _config()) if not t["done"] and t["kind"] == "task"]
    consent = await consent_report.report(state)
    return {
        "operational_consumers": len(rows),
        "pending_classification": sum(1 for r in rows if r["coverage_status"] in ("", "UNKNOWN")),
        "coverage_confirmed": sum(1 for r in rows if r["coverage_status"] in ("aca_vigente", "otro_seguro", "sin_seguro")),
        "coverage_unknown": sum(1 for r in rows if r["coverage_status"] in ("", "UNKNOWN")),
        "consent_by_channel": consent["counts"],
        "call_requests": sum(1 for r in rows if r["call_status"] in ("requested", "scheduled")),
        "open_tasks": len(tasks),
        "explicit_interest": sum(1 for r in rows if (r["interest_topic"] or "NOT_IDENTIFIED") != "NOT_IDENTIFIED"
                                 or r["call_status"] in ("requested", "scheduled")),
    }


def _lead_quality(row) -> str:
    has_name = bool((row["full_name"] or "").strip())
    # A phone counts only when it is valid; an unusable number is not a contact.
    has_phone = bool(consumers.normalize_phone(row["phone"] or ""))
    if has_name and has_phone:
        return "completo"
    if has_phone:
        return "solo_telefono"
    if has_name:
        return "solo_nombre"
    return "sin_contacto"


def _lead_needs(row) -> list[str]:
    needs = []
    if (row["coverage_status"] or "UNKNOWN") == "UNKNOWN":
        needs.append("confirmar_cobertura")
    if (row["interest_line"] or "UNKNOWN") == "UNKNOWN":
        needs.append("confirmar_interes")
    if (row["relation"] or "unknown") == "unknown":
        needs.append("confirmar_relacion")
    if not (row["state_verified"] or "").strip():
        needs.append("confirmar_estado")
    return needs


def _lead_contact(row, last_contact: str | None) -> str:
    if row["call_status"] in ("requested", "scheduled"):
        return "llamada_solicitada"
    if (row["interest_topic"] or "NOT_IDENTIFIED") != "NOT_IDENTIFIED":
        return "interesado"
    if last_contact:
        return "contactado"
    return "sin_contacto"


CONSOLIDADO_FILE = "CONSOLIDADO2026.xlsx"


@router.get("/api/crm/leads")
async def crm_leads(request: Request, need: str = "", contact: str = "", limit: int = 300, source_group: str = ""):
    """LEADS TRABAJABLES: only people with a name and a valid phone. Counts and a filtered list.
    Nothing is sent, called or changed from this screen."""
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import consent_report
    state, config = _state(), _config()
    licensed = list(config.icp.licensed_states)
    all_rows = await _rows(state, "SELECT * FROM consumers WHERE import_status != ? ORDER BY full_name, id",
                           (consumers.TEST_RECORD,))
    rows = [r for r in all_rows if _lead_quality(r) == "completo"]
    # Two groups by file of origin (provenance only). Same priorities and rules for both.
    by_group = {"consolidado": 0, "clinica": 0}
    dup_by_group = {"consolidado": 0, "clinica": 0}
    for r in rows:
        key = "consolidado" if (r["source_file"] or "") == CONSOLIDADO_FILE else "clinica"
        by_group[key] += 1
        if r["possible_duplicate_of"]:
            dup_by_group[key] += 1
    if source_group in by_group:
        rows = [r for r in rows if (
            (r["source_file"] or "") == CONSOLIDADO_FILE) == (source_group == "consolidado")]
    last = {r["consumer_id"]: r["at"] for r in await _rows(
        state, "SELECT consumer_id, MAX(created_at) AS at FROM consumer_activities GROUP BY consumer_id")}
    consent = (await consent_report.report(state))["counts"]
    counts = {
        "total": len(rows),
        "por_grupo": by_group,
        "duplicados_por_grupo": dup_by_group,
        "fuera_de_esta_fase": len(all_rows) - sum(by_group.values()),
        "duplicados_marcados": sum(1 for r in rows if r["possible_duplicate_of"]),
        "contact": {}, "segment": {}, "needs": {}, "source_file": {},
        "listos": {
            "registro_de_interes": len(rows),
            "sms_con_consentimiento": consent.get("sms", {}).get("documentado", 0),
            "llamada_con_consentimiento": consent.get("call", {}).get("documentado", 0),
        },
    }
    matches = []
    for row in rows:
        n = _lead_needs(row)
        c = _lead_contact(row, last.get(row["id"]))
        seg = consumers.commercial_segment(row, licensed)
        counts["contact"][c] = counts["contact"].get(c, 0) + 1
        counts["segment"][seg] = counts["segment"].get(seg, 0) + 1
        counts["source_file"][row["source_file"] or ""] = counts["source_file"].get(row["source_file"] or "", 0) + 1
        for item in n:
            counts["needs"][item] = counts["needs"].get(item, 0) + 1
        if need and need not in n:
            continue
        if contact and c != contact:
            continue
        matches.append({"id": row["id"], "name": row["full_name"], "phone": row["phone"],
                        "quality": "completo", "needs": n, "contact": c, "segment": seg,
                        "possible_duplicate": bool(row["possible_duplicate_of"]),
                        "source_file": row["source_file"]})
    # Priority: requested calls, then interest, then contacted, then the rest; complete records first.
    rank_contact = {"llamada_solicitada": 0, "interesado": 1, "contactado": 2, "sin_contacto": 3}
    rank_quality = {"completo": 0, "solo_telefono": 1, "solo_nombre": 2, "sin_contacto": 3}
    matches.sort(key=lambda m: (rank_contact[m["contact"]], rank_quality[m["quality"]], m["name"] or ""))
    shown = matches[:max(1, min(limit, 1000))]
    return {"counts": counts, "leads": shown, "shown": len(shown),
            "rule": "Filters only. Nothing is sent, called or changed from this screen."}


@router.get("/api/crm/comercial-areas")
async def crm_comercial_areas(request: Request):
    """New ACA prospects only, live from Sellbird. Renewals and existing clients are not reported here."""
    if (refused := _only_user(request)) is not None:
        return refused
    rows = await _rows(_state(), """
        SELECT c.call_status, c.interest_topic, cl.stage
        FROM consumers c LEFT JOIN consumer_lines cl ON cl.consumer_id = c.id AND cl.line = 'aca'
        WHERE c.import_status != ? AND c.relation = 'prospect' AND c.interest_line = 'aca'""",
        (consumers.TEST_RECORD,))
    closed = ("closed_won", "closed_lost")
    prospects = {
        "total": len(rows),
        "pendientes_seguimiento": sum(1 for r in rows if r["stage"] not in closed and r["call_status"] != "done"),
        "interesados": sum(1 for r in rows if (r["interest_topic"] or "NOT_IDENTIFIED") != "NOT_IDENTIFIED"),
        "llamadas_solicitadas": sum(1 for r in rows if r["call_status"] in ("requested", "scheduled")),
        "renovados_o_inscritos": sum(1 for r in rows if r["stage"] in ("enrolled", "closed_won")),
        "no_interesados": sum(1 for r in rows if r["stage"] == "closed_lost"),
    }
    return {"nuevos_prospectos_aca": prospects,
            "rule": "Counts only. Nothing is sent, called or imported from this screen."}


@router.get("/api/crm/consent/{consumer_id}")
async def crm_consent_card(request: Request, consumer_id: str):
    """Consent per channel for one consumer, with its history. Shown in the consumer's file only."""
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import consent_form
    try:
        return await consent_form.summary(_state(), consumer_id)
    except consent_form.ConsentFormError as exc:
        return _refuse(str(exc), 404)


@router.post("/api/crm/consent/{consumer_id}")
async def crm_consent_record(request: Request, consumer_id: str):
    """Record one channel's consent, revocation or STOP. Each call is one channel and one action."""
    if (refused := _only_user(request)) is not None:
        return refused
    from sellbird import consent_form
    body = await _body(request)
    try:
        status = await consent_form.record(
            _state(), consumer_id, channel=str(body.get("channel", "")), action=str(body.get("action", "")),
            obtained_by=str(body.get("obtained_by", "")), documented_by=str(body.get("documented_by", "")),
            source=str(body.get("source", "")), words=str(body.get("words", "")), scope=str(body.get("scope", "")))
    except consent_form.ConsentFormError as exc:
        return _refuse(str(exc))
    return {"success": True, "status": status}
