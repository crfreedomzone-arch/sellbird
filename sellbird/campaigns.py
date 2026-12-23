"""SMS campaigns with manual approval.

A campaign is prepared, checked and approved by a person before anything can
be sent. The agent may draft and prepare; it cannot approve, and nothing here
sends a message unless a person approved the exact text and the exact audience
(see ``authorise`` and ``send_approved``).

Lifecycle::

    DRAFT -> VALIDATING -> PENDING_APPROVAL -> APPROVED -> SENDING -> COMPLETED
                                   |               |          \\-> FAILED (terminal)
                                   v               v
                               REJECTED         DRAFT   (any edit invalidates)
    DRAFT / PENDING_APPROVAL / APPROVED / REJECTED --> CANCELLED (terminal)

A campaign reaches SENDING only from APPROVED, and APPROVED only through an
approval row that still matches the stored text (body hash and version), the
stored audience (audience hash and exact recipient count), and a recipient
review done after the last change. An edit moves the campaign back to DRAFT and
invalidates its approvals, so approving again is required.

Every send is gated again per recipient at send time: suppression (STOP and
do-not-contact), consent and quiet hours, through the same consent gate the
texting module uses. The provider is an interface (``SmsProvider``); Sellbird
ships none connected, so ``NullProvider`` refuses before any state changes.
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

import aiosqlite

from sellbird import consent as consent_mod
from sellbird.texting import MAX_LENGTH, STOP_LINE

DRAFT = "DRAFT"
VALIDATING = "VALIDATING"
PENDING_APPROVAL = "PENDING_APPROVAL"
APPROVED = "APPROVED"
SENDING = "SENDING"
COMPLETED = "COMPLETED"
REJECTED = "REJECTED"
CANCELLED = "CANCELLED"
FAILED = "FAILED"
# Paused because the HP STOP gate could not be verified (or the sync is stale).
# Nothing is sent while paused; resume() continues the same approved campaign.
WAITING_HP = "WAITING_HP"

STATES = (DRAFT, VALIDATING, PENDING_APPROVAL, APPROVED, SENDING, COMPLETED,
          REJECTED, CANCELLED, FAILED, WAITING_HP)

# Gate codes that pause a campaign instead of holding one recipient.
HP_PAUSE_CODES = frozenset({"hp_unavailable", "sync_stale"})

# Every move the module allows. Anything not listed is refused.
TRANSITIONS: dict[str, frozenset[str]] = {
    DRAFT: frozenset({VALIDATING, CANCELLED}),
    VALIDATING: frozenset({PENDING_APPROVAL, DRAFT}),
    PENDING_APPROVAL: frozenset({APPROVED, REJECTED, CANCELLED, DRAFT}),
    APPROVED: frozenset({SENDING, DRAFT, CANCELLED}),
    SENDING: frozenset({COMPLETED, FAILED, WAITING_HP}),
    WAITING_HP: frozenset({SENDING, CANCELLED, FAILED}),
    REJECTED: frozenset({DRAFT}),
    COMPLETED: frozenset(),
    CANCELLED: frozenset(),
    FAILED: frozenset(),
}

# Recorded as the approver only by a person. An agent or the system never approves.
NOT_A_PERSON = frozenset({"agent", "claude", "sellbird", "system", "auto", "bot", "ai"})

# Words that promise, price or invent. A person still reviews every text; this
# only stops the obvious cases from reaching the approval step.
PROMISE_WORDS = ("guarantee", "garantiz", "gratis", "free ", "discount", "descuento",
                 "ahorr", "save ", "premium", "$", "%")

SMS_SEGMENT = 160          # GSM-7 characters per segment
SMS_SEGMENT_UNICODE = 70   # UCS-2 (any accented character or emoji)


class CampaignError(Exception):
    """A request Sellbird refuses. The message says why, in plain words."""


class TransitionError(CampaignError):
    pass


class ApprovalError(CampaignError):
    pass


class OutboundBlocked(CampaignError):
    """An SMS campaign to a line that may not be texted: consumer lines are inbound only."""


class NotConnected(CampaignError):
    """No SMS provider is connected, so nothing can be sent."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _id() -> str:
    return uuid.uuid4().hex[:12]


def body_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def audience_hash(eligible: list[tuple[str, str]]) -> str:
    """Identity of an audience: the sorted (consumer id, phone) pairs of eligible recipients."""
    payload = json.dumps(sorted(eligible), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def segments(body: str) -> int:
    size = SMS_SEGMENT if body.isascii() else SMS_SEGMENT_UNICODE
    return max(1, math.ceil(len(body) / size))


def validate_body(body: str) -> list[str]:
    """Problems that stop a text from being submitted. An empty list means it passes."""
    problems: list[str] = []
    text = body.strip()
    if not text:
        problems.append("the text is empty")
        return problems
    if len(text) > MAX_LENGTH:
        problems.append(f"the text is {len(text)} characters; the limit is {MAX_LENGTH}")
    if STOP_LINE not in text:
        problems.append(f"the text must include the opt-out line: {STOP_LINE!r}")
    if any(mark in text for mark in "{}[]"):
        problems.append("the text has an unfilled placeholder (a brace or bracket)")
    lowered = text.lower()
    for word in PROMISE_WORDS:
        if word in lowered:
            problems.append(f"the text contains {word.strip()!r}: no promises, prices or "
                            "percentages without a source a person has checked")
    return problems


def _config_lines(config) -> tuple[str, ...]:
    return tuple(getattr(getattr(config, "icp", None), "lines", ()) or ())


def outbound_allowed(config, line: str) -> bool:
    """True only for a business line whose config allows outbound contact.
    Individual (consumer) lines are inbound only, and an unknown line is refused."""
    for bl in getattr(config, "business_lines", None) or []:
        if bl.key == line:
            return bool(bl.outbound_allowed) and bl.direction == "outbound_allowed" and bl.customer != "individual"
    return False


def require_outbound(config, line: str) -> None:
    """Refuse any SMS campaign to a line that may not be contacted first."""
    if not outbound_allowed(config, line):
        raise OutboundBlocked(
            f"SMS campaigns to {line!r} are blocked: this line is inbound only. "
            "Sellbird does not start a text to a consumer.")


def sender_label(config) -> str:
    """The sender shown in the preview. No provider is connected, so no number exists yet."""
    company = getattr(getattr(config, "persona", None), "company", "") or "your company"
    return f"{company} (sending number pending: no SMS provider connected)"


@dataclass
class Message:
    """What the provider receives: one text to one phone."""
    to: str
    body: str
    sender: str


class SmsProvider(Protocol):
    """The interface a real SMS provider must implement. Not connected here."""

    def ready(self) -> bool: ...

    def send(self, message: Message) -> str:
        """Send one text and return the provider's reference for it."""
        ...


class NullProvider:
    """Stands in while no provider is connected. It sends nothing."""

    def ready(self) -> bool:
        return False

    def send(self, message: Message) -> str:
        raise NotConnected("no SMS provider is connected, so nothing is sent")


async def _row(state, sql: str, args=()) -> dict | None:
    async with state._connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, args) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def _rows(state, sql: str, args=()) -> list[dict]:
    async with state._connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, args) as cursor:
            return [dict(r) for r in await cursor.fetchall()]


async def _campaign(state, campaign_id: str) -> dict:
    row = await _row(state, "SELECT * FROM sms_campaigns WHERE id = ?", (campaign_id,))
    if row is None:
        raise CampaignError(f"there is no campaign {campaign_id!r}")
    return row


async def _move(db, campaign_id: str, to: str, *, frm: str | None = None) -> None:
    """Change status atomically. Refuses a move the table does not allow."""
    async with db.execute("SELECT status FROM sms_campaigns WHERE id = ?", (campaign_id,)) as cursor:
        found = await cursor.fetchone()
    if found is None:
        raise CampaignError(f"there is no campaign {campaign_id!r}")
    current = found[0]
    if frm is not None and current != frm:
        raise TransitionError(f"the campaign is {current}, not {frm}, so it cannot move to {to}")
    if to not in TRANSITIONS[current]:
        raise TransitionError(f"a {current} campaign cannot move to {to}")
    await db.execute("UPDATE sms_campaigns SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                     (to, _now(), campaign_id, current))


async def _invalidate_approvals(db, campaign_id: str, reason: str) -> None:
    await db.execute(
        "UPDATE campaign_approvals SET invalidated_at = ?, invalidated_reason = ? "
        "WHERE campaign_id = ? AND invalidated_at = '' AND decision = 'approved'",
        (_now(), reason, campaign_id))


async def _edit_begin(state, campaign_id: str, reason: str) -> None:
    """Every change goes through here. A change after approval sends the campaign back to DRAFT."""
    campaign = await _campaign(state, campaign_id)
    status = campaign["status"]
    if status in (COMPLETED, CANCELLED, FAILED, SENDING):
        raise TransitionError(f"a {status} campaign can no longer be changed")
    async with state._connect() as db:
        if status != DRAFT:
            await _move(db, campaign_id, DRAFT)
        await _invalidate_approvals(db, campaign_id, reason)
        await db.execute("UPDATE sms_campaigns SET reviewed_audience_hash = '', reviewed_by = '', "
                         "approval_id = '', updated_at = ? WHERE id = ?", (_now(), campaign_id))
        await db.commit()


async def create(state, *, name: str, line: str, objective: str, config,
                 body: str = "", by: str = "you") -> str:
    """Create a campaign in DRAFT. Nothing is sent or scheduled."""
    if not name.strip():
        raise CampaignError("a campaign needs a name")
    if line not in _config_lines(config):
        raise CampaignError(f"{line!r} is not a line in this configuration")
    require_outbound(config, line)
    campaign_id = _id()
    now = _now()
    async with state._connect() as db:
        await db.execute(
            "INSERT INTO sms_campaigns (id, name, line, objective, body, body_version, body_hash, sender, "
            "status, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (campaign_id, name.strip(), line, objective.strip(), body,
             1 if body else 0, body_hash(body) if body else "", sender_label(config),
             DRAFT, by, now, now))
        await db.commit()
    return campaign_id


async def set_body(state, campaign_id: str, body: str, *, by: str = "you") -> int:
    """Change the text. Returns the new version. Invalidates any approval of the old text."""
    await _edit_begin(state, campaign_id, f"text changed by {by}")
    campaign = await _campaign(state, campaign_id)
    version = int(campaign["body_version"]) + 1
    async with state._connect() as db:
        await db.execute(
            "UPDATE sms_campaigns SET body = ?, body_version = ?, body_hash = ?, updated_at = ? WHERE id = ?",
            (body, version, body_hash(body), _now(), campaign_id))
        await db.commit()
    return version


# The list a record came from is provenance. It never chooses who is texted.
FORBIDDEN_CRITERIA = frozenset({"source_segment"})


async def set_criteria(state, campaign_id: str, criteria: dict, *, by: str = "you") -> None:
    """Change who is selected. Invalidates any approval of the old audience."""
    banned = sorted(FORBIDDEN_CRITERIA & set(criteria))
    if banned:
        raise CampaignError(f"{', '.join(banned)} cannot select an audience: it is provenance only")
    await _edit_begin(state, campaign_id, f"audience changed by {by}")
    async with state._connect() as db:
        await db.execute("UPDATE sms_campaigns SET criteria_json = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(criteria, sort_keys=True), _now(), campaign_id))
        await db.commit()


async def _suppressed(state, phone: str) -> str:
    """Why this number is on a suppression list, or '' when it is not."""
    row = await _row(state, "SELECT reason FROM sms_suppressions WHERE phone = ?", (phone,))
    if row:
        return f"on the SMS suppression list ({row['reason']})"
    blocked = await state.phone_blocked(phone)
    if blocked:
        return "on the do-not-contact list" if blocked != "opted_out" else "replied STOP"
    return ""


async def prepare_audience(state, campaign_id: str, config) -> dict:
    """Select recipients from the consumer base and store each one, eligible or excluded, with its reason.

    Rebuilds the list from scratch, so it runs only on a DRAFT campaign. Nobody is merged:
    two records with the same phone are both kept, and the second is excluded as a duplicate."""
    campaign = await _campaign(state, campaign_id)
    if campaign["status"] not in (DRAFT, VALIDATING):
        raise TransitionError("the audience can be prepared only while the campaign is in DRAFT")
    criteria = json.loads(campaign["criteria_json"] or "{}")
    country = getattr(getattr(config, "texting", None), "default_country_code", "1")

    sql = ("SELECT id, full_name, phone, relation, interest_line, state_verified, source_sheet, "
           "source_row, import_batch_id, do_not_contact FROM consumers WHERE import_status = 'active' "
           "AND interest_line = ?")
    args: list = [campaign["line"]]
    relations = criteria.get("relation") or []
    if relations:
        sql += f" AND relation IN ({','.join('?' * len(relations))})"
        args += list(relations)
    states_wanted = criteria.get("state") or []
    if states_wanted:
        sql += f" AND state_verified IN ({','.join('?' * len(states_wanted))})"
        args += list(states_wanted)
    sql += " ORDER BY source_sheet, source_row, id"
    candidates = await _rows(state, sql, args)

    rows: list[tuple] = []
    eligible_first: dict[str, str] = {}   # phone -> consumer id that is eligible
    counts: dict[str, int] = {}
    duplicates: dict[str, list[str]] = {}
    for c in candidates:
        phone = consent_mod.normalise_phone(c["phone"] or "", country)
        if phone:
            duplicates.setdefault(phone, []).append(c["id"])
        if not phone:
            decision, reason, dup_of = "excluded", "no_phone", ""
        elif c["do_not_contact"]:
            decision, reason, dup_of = "excluded", "do_not_contact: marked on the consumer record", ""
        elif (why := await _suppressed(state, phone)):
            decision, reason, dup_of = "excluded", f"suppressed: {why}", ""
        elif phone in eligible_first:
            decision, reason, dup_of = "excluded", "duplicate_phone", eligible_first[phone]
        else:
            verdict = await consent_mod.check(state, config, channel="sms", phone=phone)
            if verdict.allowed or verdict.code == consent_mod.QUIET_HOURS:
                # Quiet hours wait until send time; they do not drop the recipient.
                decision, reason, dup_of = "eligible", "", ""
                eligible_first[phone] = c["id"]
            else:
                decision, reason, dup_of = "excluded", f"no consent: {verdict.reason}", ""
        counts[decision] = counts.get(decision, 0) + 1
        rows.append((_id(), campaign_id, c["id"], phone, c["source_sheet"] or "",
                     c["source_row"], c["import_batch_id"] or "", decision, reason, dup_of, _now()))

    eligible = sorted((cid, ph) for ph, cid in eligible_first.items())
    digest = audience_hash(eligible)
    async with state._connect() as db:
        await db.execute("DELETE FROM campaign_recipients WHERE campaign_id = ?", (campaign_id,))
        await db.executemany(
            "INSERT INTO campaign_recipients (id, campaign_id, consumer_id, phone, source_sheet, "
            "source_row, import_batch_id, decision, reason, duplicate_of, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        await db.execute(
            "UPDATE sms_campaigns SET audience_hash = ?, recipient_count = ?, reviewed_audience_hash = '', "
            "reviewed_by = '', updated_at = ? WHERE id = ?",
            (digest, len(eligible), _now(), campaign_id))
        await db.commit()
    shared = {phone: ids for phone, ids in duplicates.items() if len(ids) > 1}
    return {"candidates": len(candidates), "eligible": counts.get("eligible", 0),
            "excluded": counts.get("excluded", 0), "audience_hash": digest,
            "duplicate_phones": shared}


async def _recipients(state, campaign_id: str) -> list[dict]:
    return await _rows(state, "SELECT * FROM campaign_recipients WHERE campaign_id = ? "
                              "ORDER BY source_sheet, source_row, id", (campaign_id,))


def _eligible_pairs(recipients: list[dict]) -> list[tuple[str, str]]:
    return [(r["consumer_id"], r["phone"]) for r in recipients if r["decision"] == "eligible"]


async def preview(state, campaign_id: str, config) -> dict:
    """What a person reviews before approval. Reads only."""
    campaign = await _campaign(state, campaign_id)
    recipients = await _recipients(state, campaign_id)
    excluded: dict[str, int] = {}
    for r in recipients:
        if r["decision"] == "excluded":
            key = r["reason"].split(":")[0]
            excluded[key] = excluded.get(key, 0) + 1
    shared: dict[str, list[str]] = {}
    for r in recipients:
        if r["phone"]:
            shared.setdefault(r["phone"], []).append(r["consumer_id"])
    body = campaign["body"] or ""
    return {
        "campaign_id": campaign_id,
        "name": campaign["name"],
        "line": campaign["line"],
        "objective": campaign["objective"],
        "status": campaign["status"],
        "body": body,
        "body_version": campaign["body_version"],
        "body_hash": campaign["body_hash"],
        "body_problems": validate_body(body) if body else ["no text yet"],
        "sender": campaign["sender"],
        "criteria": json.loads(campaign["criteria_json"] or "{}"),
        "recipient_count": campaign["recipient_count"],
        "audience_hash": campaign["audience_hash"],
        "reviewed": bool(campaign["reviewed_audience_hash"])
                    and campaign["reviewed_audience_hash"] == campaign["audience_hash"],
        "excluded_by_reason": excluded,
        "duplicate_phones": {p: ids for p, ids in shared.items() if len(ids) > 1},
        "segments_per_message": segments(body) if body else 0,
        "cost_estimate": "not available: no SMS provider is connected",
        "recipients": [{k: r[k] for k in ("consumer_id", "phone", "decision", "reason",
                                          "duplicate_of", "source_sheet", "source_row",
                                          "send_status")} for r in recipients],
    }


async def submit(state, campaign_id: str, config, *, by: str) -> dict:
    """DRAFT -> VALIDATING -> PENDING_APPROVAL, or back to DRAFT with the problems listed."""
    campaign = await _campaign(state, campaign_id)
    require_outbound(config, campaign["line"])
    if campaign["status"] != DRAFT:
        raise TransitionError(f"only a DRAFT campaign can be submitted; this one is {campaign['status']}")
    async with state._connect() as db:
        await _move(db, campaign_id, VALIDATING, frm=DRAFT)
        await db.commit()
    try:
        problems = validate_body(campaign["body"] or "") if campaign["body"] else ["no text yet"]
        if campaign["line"] not in _config_lines(config):
            problems.append(f"line {campaign['line']!r} is not in this configuration")
        if not problems:
            result = await prepare_audience(state, campaign_id, config)
            if result["eligible"] == 0:
                problems.append("no recipient is eligible: nothing to approve")
    except Exception:
        # Never stranded in VALIDATING: a failed check goes back to DRAFT, then the error is raised.
        async with state._connect() as db:
            await _move(db, campaign_id, DRAFT, frm=VALIDATING)
            await db.commit()
        raise
    async with state._connect() as db:
        await _move(db, campaign_id, PENDING_APPROVAL if not problems else DRAFT, frm=VALIDATING)
        await db.commit()
    if problems:
        return {"status": DRAFT, "problems": problems}
    return {"status": PENDING_APPROVAL, "problems": [], "by": by}


async def review_recipients(state, campaign_id: str, *, by: str) -> str:
    """A person has looked at the recipient list. Approval needs this for the current audience."""
    if (by or "").strip().lower() in NOT_A_PERSON or not (by or "").strip():
        raise ApprovalError("a person must review the recipients, not an agent or the system")
    campaign = await _campaign(state, campaign_id)
    if campaign["status"] not in (DRAFT, PENDING_APPROVAL):
        raise TransitionError(f"recipients are reviewed while DRAFT or PENDING_APPROVAL, not {campaign['status']}")
    async with state._connect() as db:
        await db.execute("UPDATE sms_campaigns SET reviewed_audience_hash = audience_hash, reviewed_by = ?, "
                         "updated_at = ? WHERE id = ?", (by.strip(), _now(), campaign_id))
        await db.commit()
    return campaign["audience_hash"]


async def approve(state, campaign_id: str, *, by: str, reason: str = "") -> str:
    """Approve the exact text and audience now shown. Returns the approval id."""
    approver = (by or "").strip()
    if not approver or approver.lower() in NOT_A_PERSON:
        raise ApprovalError("only a named person can approve a campaign")
    campaign = await _campaign(state, campaign_id)
    if campaign["status"] != PENDING_APPROVAL:
        raise TransitionError(f"only a PENDING_APPROVAL campaign can be approved; this one is {campaign['status']}")
    if campaign["reviewed_audience_hash"] != campaign["audience_hash"] or not campaign["reviewed_by"]:
        raise ApprovalError("review the recipients first (campaigns review), for the audience as it is now")
    recipients = await _recipients(state, campaign_id)
    pairs = _eligible_pairs(recipients)
    digest = audience_hash(pairs)
    if digest != campaign["audience_hash"] or len(pairs) != campaign["recipient_count"]:
        raise ApprovalError("the recipient list no longer matches the approved count: prepare it again")
    approval_id = _id()
    async with state._connect() as db:
        await db.execute(
            "INSERT INTO campaign_approvals (id, campaign_id, body_version, body_hash, audience_hash, "
            "recipient_count, decision, approved_by, reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (approval_id, campaign_id, campaign["body_version"], campaign["body_hash"],
             digest, len(pairs), "approved", approver, reason, _now()))
        await _move(db, campaign_id, APPROVED, frm=PENDING_APPROVAL)
        await db.execute("UPDATE sms_campaigns SET approval_id = ?, updated_at = ? WHERE id = ?",
                         (approval_id, _now(), campaign_id))
        await db.commit()
    return approval_id


async def reject(state, campaign_id: str, *, by: str, reason: str) -> None:
    approver = (by or "").strip()
    if not approver or approver.lower() in NOT_A_PERSON:
        raise ApprovalError("only a named person can reject a campaign")
    campaign = await _campaign(state, campaign_id)
    async with state._connect() as db:
        await _move(db, campaign_id, REJECTED, frm=PENDING_APPROVAL)
        await db.execute(
            "INSERT INTO campaign_approvals (id, campaign_id, body_version, body_hash, audience_hash, "
            "recipient_count, decision, approved_by, reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (_id(), campaign_id, campaign["body_version"], campaign["body_hash"],
             campaign["audience_hash"], campaign["recipient_count"], "rejected", approver,
             reason, _now()))
        await db.commit()


async def cancel(state, campaign_id: str, *, by: str, reason: str) -> None:
    campaign = await _campaign(state, campaign_id)
    if campaign["status"] in (SENDING, COMPLETED, FAILED, CANCELLED):
        raise TransitionError(f"a {campaign['status']} campaign cannot be cancelled")
    async with state._connect() as db:
        await _move(db, campaign_id, CANCELLED)
        await _invalidate_approvals(db, campaign_id, f"cancelled by {by}: {reason}")
        await db.execute("UPDATE sms_campaigns SET note = ?, updated_at = ? WHERE id = ?",
                         (reason, _now(), campaign_id))
        await db.commit()


async def reopen(state, campaign_id: str) -> None:
    """A REJECTED campaign goes back to DRAFT to be changed."""
    async with state._connect() as db:
        await _move(db, campaign_id, DRAFT, frm=REJECTED)
        await db.commit()


async def _check_approval(state, campaign: dict) -> None:
    """Refuse unless the stored approval still matches the text and the audience. Invalidates it if not."""
    approval = await _row(state, "SELECT * FROM campaign_approvals WHERE id = ?",
                          (campaign["approval_id"],)) if campaign["approval_id"] else None
    problems = []
    if approval is None:
        problems.append("there is no approval")
    else:
        if approval["campaign_id"] != campaign["id"]:
            problems.append("the approval belongs to another campaign")
        if approval["decision"] != "approved" or approval["invalidated_at"]:
            problems.append("the approval is not valid")
        # Recompute from the text itself: a stored hash column could be left stale by an edit.
        if (approval["body_hash"] != body_hash(campaign["body"] or "")
                or approval["body_version"] != campaign["body_version"]):
            problems.append("the text changed after approval")
        if approval["audience_hash"] != campaign["audience_hash"] or approval["recipient_count"] != campaign["recipient_count"]:
            problems.append("the audience changed after approval")
        recipients = await _recipients(state, campaign["id"])
        pairs = _eligible_pairs(recipients)
        if audience_hash(pairs) != approval["audience_hash"] or len(pairs) != approval["recipient_count"]:
            problems.append("the stored recipients no longer match the approved list")
    if problems:
        async with state._connect() as db:
            await _invalidate_approvals(db, campaign["id"], "; ".join(problems))
            await _move(db, campaign["id"], DRAFT, frm=APPROVED)
            await db.commit()
        raise ApprovalError("the approval is no longer valid: " + "; ".join(problems))


async def send_approved(state, campaign_id: str, config, provider: SmsProvider, *, now=None,
                        sms_gate=None) -> dict:
    """Send an approved campaign once. Refuses before changing anything unless everything checks out.
    ``now`` fixes the clock for the quiet-hours check (tests); None means the current time.
    ``sms_gate`` is the HP STOP gate (texting.hp_sms_gate). A recipient it does not allow is held."""
    if not provider.ready():
        raise NotConnected("no SMS provider is connected: nothing is sent and the campaign is unchanged")
    campaign = await _campaign(state, campaign_id)
    require_outbound(config, campaign["line"])
    if campaign["status"] != APPROVED:
        raise TransitionError(f"only an APPROVED campaign can be sent; this one is {campaign['status']}")
    await _check_approval(state, campaign)
    async with state._connect() as db:
        await _move(db, campaign_id, SENDING, frm=APPROVED)
        await db.commit()

    return await _send_out(state, campaign_id, config, provider, now=now, sms_gate=sms_gate)


async def resume(state, campaign_id: str, config, provider: SmsProvider, *, now=None, sms_gate=None) -> dict:
    """Continue a WAITING_HP campaign once HP answers. Same approval, same checks, same once-only rule."""
    if sms_gate is None:
        # Resuming without the STOP gate would skip the check that paused it. Never allowed.
        raise NotConnected("resume needs the HP STOP gate: nothing is sent without it")
    if not provider.ready():
        raise NotConnected("no SMS provider is connected: nothing is sent and the campaign is unchanged")
    campaign = await _campaign(state, campaign_id)
    require_outbound(config, campaign["line"])
    if campaign["status"] != WAITING_HP:
        raise TransitionError(f"only a WAITING_HP campaign can be resumed; this one is {campaign['status']}")
    await _check_approval(state, campaign)
    async with state._connect() as db:
        await _move(db, campaign_id, SENDING, frm=WAITING_HP)
        await db.commit()
    return await _send_out(state, campaign_id, config, provider, now=now, sms_gate=sms_gate)


async def _send_out(state, campaign_id: str, config, provider: SmsProvider, *, now, sms_gate) -> dict:
    """The send loop. Caller has already moved the campaign to SENDING.

    Each recipient is marked 'sending' and committed BEFORE the provider is called. If
    Sellbird stops after that point, recover_interrupted turns it into 'unknown': a
    recipient is never sent to twice by this loop."""
    campaign = await _campaign(state, campaign_id)
    sent = held = failed = unknown = 0
    final = FAILED
    paused = False
    try:
        for r in await _recipients(state, campaign_id):
            # Only recipients never sent to: a second run cannot send the same text twice.
            if r["decision"] != "eligible" or r["send_status"] != "not_sent":
                continue
            why = await _suppressed(state, r["phone"])
            verdict = None if why else await consent_mod.check(state, config, channel="sms", phone=r["phone"],
                                                               now=now)
            if why or (verdict and not verdict.allowed):
                held += 1
                await _set_send_status(state, r["id"], "held", why or verdict.reason)
                continue
            # Commercial authorisation per contact and line: default deny, reason recorded.
            from sellbird import commercial_gate
            commercial = await commercial_gate.evaluate(state, phone=r["phone"], line=campaign["line"])
            if not commercial.allowed:
                held += 1
                await _set_send_status(state, r["id"], "held", f"{commercial.as_text()}: {commercial.reason}")
                continue
            if sms_gate is not None:
                hp = sms_gate.check(r["phone"], now)
                if not hp.allowed:
                    if hp.code in HP_PAUSE_CODES:
                        # Not this recipient's fault: stop here and wait. The rest stay not_sent.
                        paused = True
                        break
                    held += 1
                    await _set_send_status(state, r["id"], "held", hp.reason)
                    continue
            async with state._connect() as db:
                cursor = await db.execute(
                    "UPDATE campaign_recipients SET send_status = 'sending', reason = ? "
                    "WHERE id = ? AND send_status = 'not_sent'", (f"{commercial.as_text()}", r["id"]))
                await db.commit()
                claimed = cursor.rowcount == 1
            if not claimed:
                continue
            try:
                ref = provider.send(Message(to=r["phone"], body=campaign["body"], sender=campaign["sender"]))
            except Exception as exc:  # the provider's own failure is recorded per recipient
                # Ambiguous: the provider may have accepted the text. Never resent automatically.
                unknown += 1
                await _set_send_status(state, r["id"], "unknown", f"{type(exc).__name__}: {str(exc)[:180]}")
                continue
            sent += 1
            async with state._connect() as db:
                await db.execute(
                    "INSERT INTO sms_messages (id, campaign_id, recipient_id, phone, direction, kind, body, "
                    "provider_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (_id(), campaign_id, r["id"], r["phone"], "out", "sent",
                     campaign["body"], str(ref), _now()))
                await db.execute("UPDATE campaign_recipients SET send_status = 'sent' WHERE id = ?", (r["id"],))
                await db.commit()
        final = WAITING_HP if paused else COMPLETED
    finally:
        # COMPLETED when the loop finished, WAITING_HP when paused for HP, FAILED when cut short by an error.
        async with state._connect() as db:
            await _move(db, campaign_id, final, frm=SENDING)
            await db.execute("UPDATE sms_campaigns SET sent_at = ?, updated_at = ? WHERE id = ?",
                             (_now() if final == COMPLETED else "", _now(), campaign_id))
            await db.commit()
    result = {"sent": sent, "held": held, "failed": failed, "status": final}
    if unknown:
        result["unknown"] = unknown
    return result


async def _set_send_status(state, recipient_id: str, status: str, reason: str) -> None:
    async with state._connect() as db:
        await db.execute("UPDATE campaign_recipients SET send_status = ?, reason = ? WHERE id = ?",
                         (status, reason, recipient_id))
        await db.commit()


async def record_inbound(state, *, phone: str, text: str, config=None,
                         campaign_id: str = "", provider_ref: str = "") -> str:
    """Store a reply. STOP suppresses the number everywhere. Returns the kind recorded."""
    country = getattr(getattr(config, "texting", None), "default_country_code", "1") if config else "1"
    number = consent_mod.normalise_phone(phone, country)
    if not number:
        raise CampaignError("the reply has no valid phone number")
    lowered = text.lower().strip()
    if consent_mod.is_stop(text):
        kind = "stop"
    elif "call" in lowered or "llam" in lowered:
        kind = "call_request"
    elif "?" in lowered or "info" in lowered:
        kind = "info_request"
    else:
        kind = "reply"
    message_id = _id()
    async with state._connect() as db:
        await db.execute(
            "INSERT INTO sms_messages (id, campaign_id, recipient_id, phone, direction, kind, body, "
            "provider_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (message_id, campaign_id, "", number, "in", kind, text[:640], provider_ref, _now()))
        if kind == "stop":
            await db.execute("INSERT OR IGNORE INTO sms_suppressions (phone, reason, source_message_id, "
                             "created_at) VALUES (?,?,?,?)", (number, "stop", message_id, _now()))
        await db.commit()
    if kind == "stop":
        await state.block_phone(number, "opted_out", source="sms_stop")
    return kind


async def record_delivery(state, *, message_id: str, delivered: bool, detail: str = "") -> None:
    """A provider's delivery report for a text we sent. Records it; a failure marks the recipient."""
    async with state._connect() as db:
        db.row_factory = _row_factory()
        async with db.execute("SELECT * FROM sms_messages WHERE id = ?", (message_id,)) as cursor:
            original = await cursor.fetchone()
        if original is None or original["direction"] != "out":
            raise CampaignError("that is not a text Sellbird sent")
        kind = "delivery_confirmed" if delivered else "delivery_error"
        await db.execute(
            "INSERT INTO sms_messages (id, campaign_id, recipient_id, phone, direction, kind, body, "
            "provider_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (_id(), original["campaign_id"], original["recipient_id"], original["phone"], "in",
             kind, detail[:200], message_id, _now()))
        if not delivered and original["recipient_id"]:
            await db.execute("UPDATE campaign_recipients SET send_status = 'delivery_error', reason = ? "
                             "WHERE id = ?", (detail[:200] or "delivery failed", original["recipient_id"]))
        await db.commit()
