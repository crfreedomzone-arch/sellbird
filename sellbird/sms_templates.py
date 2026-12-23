"""SMS template library: drafts, review and approval. Sends nothing.

A template is text with a status and a named approver. It can only be
approved when its segment is not blocked. A template is never sent from here:
sending belongs to the campaign module, which needs a person's approval and
refuses any consumer line that is not allowed outbound.

Segment blocks (lift only with a recorded decision and a new review):
* A: the bilingual appointment service is not confirmed (no provider, price, terms).
* B: compliance has not reviewed contacting people without coverage.
* C: no product catalogue entry is documented yet.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

BLOCKS = {
    "A": "el servicio de asistencia bilingüe no está confirmado (sin proveedor, precio ni condiciones)",
    "B": "falta la revisión de cumplimiento para contactar a personas sin seguro",
    "C": "ningún producto complementario está documentado en el catálogo",
}
# Words the brief forbids in client-facing text.
FORBIDDEN = ("gratis", "descuento", "ahorro", "garantiz", "sin sorpresas", "urgente",
             "lo mejor", "el más barato", "solidario")
SEGMENTS = ("A", "B", "C")
MAX_LENGTH = 320  # one SMS segment is 160 characters; allow two


class TemplateError(ValueError):
    """The template breaks a rule and is not saved or approved."""


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def check_body(body: str) -> None:
    text = (body or "").strip()
    if not text:
        raise TemplateError("the text is empty")
    if len(text) > MAX_LENGTH:
        raise TemplateError(f"the text is longer than {MAX_LENGTH} characters")
    low = text.lower()
    for word in FORBIDDEN:
        if word in low:
            raise TemplateError(f"the text uses a forbidden word: {word!r}")


async def create(state, *, name: str, segment: str, body: str, variant: str = "A",
                 products: str = "", step: int = 0, topic: str = "") -> str:
    if segment not in SEGMENTS:
        raise TemplateError("segment must be A, B or C")
    if variant not in ("A", "B"):
        raise TemplateError("variant must be A or B")
    if not (name or "").strip():
        raise TemplateError("name the template")
    if not 0 <= int(step) <= 6:
        raise TemplateError("step must be 0 (library text) or 1 to 6 (nurture sequence)")
    check_body(body)
    tid = uuid.uuid4().hex
    now = _now()
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO sms_templates (id, name, segment, variant, body, status, products,
               step, topic, created_at, updated_at) VALUES (?,?,?,?,?,'draft',?,?,?,?,?)""",
            (tid, name.strip(), segment, variant, body.strip(), (products or "").strip(),
             int(step), (topic or "").strip(), now, now))
        await db.commit()
    return tid


async def edit(state, tid: str, body: str) -> None:
    """Only a draft can change. Any change to a reviewed text returns it to draft."""
    check_body(body)
    async with state._connect() as db:
        async with db.execute("SELECT status FROM sms_templates WHERE id = ?", (tid,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise TemplateError("no such template")
        if row[0] == "retired":
            raise TemplateError("a retired template cannot change")
        await db.execute(
            """UPDATE sms_templates SET body = ?, status = 'draft', approver = '',
               reviewed_at = '', body_sha256 = '', updated_at = ? WHERE id = ?""",
            (body.strip(), _now(), tid))
        await db.commit()


async def submit(state, tid: str) -> None:
    async with state._connect() as db:
        async with db.execute("SELECT status FROM sms_templates WHERE id = ?", (tid,)) as cur:
            row = await cur.fetchone()
        if row is None or row[0] != "draft":
            raise TemplateError("only a draft can be sent for review")
        await db.execute("UPDATE sms_templates SET status = 'pending_review', updated_at = ? WHERE id = ?",
                         (_now(), tid))
        await db.commit()


async def approve(state, tid: str, *, approver: str) -> None:
    """Approve the exact text under review, by a named person, if its segment is not blocked."""
    if not (approver or "").strip():
        raise TemplateError("name the person approving the text")
    async with state._connect() as db:
        async with db.execute("SELECT segment, status, body FROM sms_templates WHERE id = ?",
                              (tid,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise TemplateError("no such template")
        segment, status, body = row
        if status != "pending_review":
            raise TemplateError("only a template under review can be approved")
        if segment in BLOCKS:
            raise TemplateError(f"segment {segment} is blocked: {BLOCKS[segment]}")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        await db.execute(
            """UPDATE sms_templates SET status = 'approved', approver = ?, reviewed_at = ?,
               body_sha256 = ?, updated_at = ? WHERE id = ?""",
            (approver.strip(), _now(), digest, _now(), tid))
        await db.commit()


async def retire(state, tid: str) -> None:
    async with state._connect() as db:
        await db.execute("UPDATE sms_templates SET status = 'retired', updated_at = ? WHERE id = ?",
                         (_now(), tid))
        await db.commit()


async def usable(state, tid: str) -> bool:
    """True only for an approved template whose text still matches its approval and whose segment is open."""
    async with state._connect() as db:
        async with db.execute("SELECT segment, status, body, body_sha256 FROM sms_templates WHERE id = ?",
                              (tid,)) as cur:
            row = await cur.fetchone()
    if row is None:
        return False
    segment, status, body, digest = row
    if status != "approved" or segment in BLOCKS:
        return False
    return hashlib.sha256(body.encode("utf-8")).hexdigest() == digest


async def list_templates(state, segment: str | None = None) -> list[dict]:
    sql = ("SELECT id, name, segment, variant, body, status, approver, reviewed_at, products "
           "FROM sms_templates")
    args: tuple = ()
    if segment:
        sql += " WHERE segment = ?"
        args = (segment,)
    sql += " ORDER BY segment, variant, name"
    async with state._connect() as db:
        async with db.execute(sql, args) as cur:
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in await cur.fetchall()]
