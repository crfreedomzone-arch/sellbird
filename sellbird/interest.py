"""Replies to commercial SMS: classify them, keep the interested people, and track the call.

Nothing here sends a text, calls anyone, or creates commercial permission. An interested
reply is not permission to contact: the commercial gate (sellbird.commercial_gate) still
decides for every outbound SMS. Only an explicit request for a call sets call_requested.

Inputs come from ez_inbound (written by sellbird.eztexting.handle_inbound, which already
handles STOP and HELP). Processing is idempotent: each inbound row is handled once, and
one phone has one prospect row."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
import uuid
from datetime import datetime, timezone

from sellbird.eztexting import INBOUND_TABLE

CLASSES = ("INTERESADO", "INTERESADO_POR_CONFIRMAR", "NO_INTERESADO", "STOP", "HELP", "REVISION_MANUAL")
TRACKING = ("PENDIENTE_DE_LLAMADA", "LLAMADO", "NO_CONTESTA", "CITA_AGENDADA", "CLIENTE", "NO_INTERESADO")
LINES = ("aca", "medicare", "unknown")
PROSPECT_CLASSES = ("INTERESADO", "INTERESADO_POR_CONFIRMAR")


def _norm(text: str) -> str:
    """Lowercase, no accents, single spaces: the matching form."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", plain.lower()).strip()


_NEG = re.compile(r"\b(no me interesa|no quiero|no gracias|no,? gracias|no me llames|not interested|no thanks|no thank you)\b")
_NEG_ALONE = re.compile(r"^no\W*$")
_YES = re.compile(r"^(si|sí|yes|si,? por favor|si por favor|por favor)\W*$")
_YES_PHRASE = re.compile(r"\b(me interesa|me interesan|estoy interesad[oa]|interesad[oa]|quiero (info|informacion|saber|cotizar|un seguro)|i am interested|i'm interested|sign me up)\b")
_QUESTION = re.compile(r"\?|\b(cuanto|cuanta|precio|costo|costos|how much|cost|detalles|informacion|info)\b")
_CALL_REQUEST = re.compile(r"\b(llam(?:a|e|ame|eme|en|arme|arnos)|call me|phone me|telefoneame|marcame)\b")
_NO_CALL = re.compile(r"\b(no me llames|no llamen|no llames|do not call|don't call|no me llamen)\b")
_ACA = re.compile(r"\b(aca|obamacare|marketplace|seguro de salud|seguro medico|health insurance)\b")
_MEDICARE = re.compile(r"\bmedicare\b")


def classify(text: str) -> dict:
    """Pure: returns {"classification", "line", "call_requested"} for one reply body.

    The order is fixed: a negation wins only when there is no clear yes. A message that
    matches both, or matches nothing clearly, is REVISION_MANUAL. Ambiguous replies are
    never interest."""
    t = _norm(text)
    if not t:
        return {"classification": "REVISION_MANUAL", "line": _line(t), "call_requested": False}

    negative = bool(_NEG.search(t) or _NEG_ALONE.match(t))
    # "no me interesa" must not also count as interest: take the negated phrases out first.
    without_negations = _NEG.sub(" ", t)
    # A yes at the start, with no "no" anywhere ("sí, Medicare", "yes, ACA"), is a yes.
    yes_start = bool(re.match(r"^(si|yes)\b", t)) and not re.search(r"\bno\b", t)
    positive = bool(_YES.match(t) or _YES_PHRASE.search(without_negations) or yes_start)
    question = bool(_QUESTION.search(t))
    no_call = bool(_NO_CALL.search(t))
    call_requested = bool(_CALL_REQUEST.search(t)) and not no_call and not negative

    if negative and positive:
        cls = "REVISION_MANUAL"
    elif negative:
        cls = "NO_INTERESADO"
    elif positive:
        cls = "INTERESADO"
    elif question:
        cls = "INTERESADO_POR_CONFIRMAR"
    else:
        cls = "REVISION_MANUAL"
    # A call request alone is an explicit request, but it is not a yes to every question.
    if cls == "REVISION_MANUAL" and call_requested:
        cls = "INTERESADO_POR_CONFIRMAR"
    return {"classification": cls, "line": _line(t), "call_requested": call_requested}


def _line(t: str) -> str:
    aca, medicare = bool(_ACA.search(t)), bool(_MEDICARE.search(t))
    if aca and medicare:
        return "unknown"          # both named: a person decides, never guessed
    if medicare:
        return "medicare"
    if aca:
        return "aca"
    return "unknown"


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def process_inbound(db_path: str) -> dict:
    """Turn new inbound replies into prospects. Idempotent; returns counts. Sends nothing."""
    con = sqlite3.connect(db_path)
    counts = {"seen": 0, "new_prospects": 0, "updated": 0, "not_prospects": 0}
    try:
        con.execute(INBOUND_TABLE)
        rows = con.execute(
            "SELECT e.dedupe_key, e.phone, e.consumer_id, e.body, e.received, e.created_at "
            "FROM ez_inbound e WHERE e.kind = 'in' AND e.dedupe_key NOT IN "
            "(SELECT source_key FROM interest_prospects) ORDER BY e.created_at, e.rowid").fetchall()
        for key, phone, consumer_id, body, received, created in rows:
            counts["seen"] += 1
            result = classify(body)
            if result["classification"] not in PROSPECT_CLASSES:
                counts["not_prospects"] += 1
                continue
            stamp = created or _now()
            with con:
                existing = con.execute("SELECT id, line FROM interest_prospects WHERE phone = ?", (phone,)).fetchone()
                if existing is None:
                    name_row = con.execute("SELECT full_name FROM consumers WHERE id = ?", (consumer_id,)).fetchone() \
                        if consumer_id else None
                    con.execute(
                        "INSERT INTO interest_prospects (id, phone, consumer_id, full_name, line, classification, "
                        "original_message, first_received, last_received, source_key, call_requested, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (uuid.uuid4().hex, phone, consumer_id or "", (name_row[0] if name_row else "") or "",
                         result["line"], result["classification"], (body or "")[:1600], stamp, stamp, key,
                         1 if result["call_requested"] else 0, _now()))
                    counts["new_prospects"] += 1
                else:
                    pid, prior_line = existing
                    # Same phone, another reply: one prospect. Conflicting lines become 'unknown'.
                    new_line = result["line"]
                    if new_line == "unknown":
                        line = prior_line                      # nothing new named
                    elif prior_line == "unknown":
                        line = new_line                        # first line named
                    elif new_line == prior_line:
                        line = prior_line
                    else:
                        line = "unknown"                       # ACA and Medicare both named: a person decides
                    con.execute(
                        "UPDATE interest_prospects SET last_received = ?, line = ?, "
                        "call_requested = MAX(call_requested, ?), updated_at = ? WHERE id = ?",
                        (stamp, line, 1 if result["call_requested"] else 0, _now(), pid))
                    counts["updated"] += 1
    finally:
        con.close()
    return counts


def list_prospects(db_path: str, *, line: str | None = None, tracking: str | None = None) -> list[dict]:
    """The view for the operator: one row per interested person."""
    con = sqlite3.connect(db_path)
    try:
        con.row_factory = sqlite3.Row
        sql = ("SELECT full_name, phone, line, classification, original_message, first_received, "
               "call_requested, tracking_status, id FROM interest_prospects WHERE 1=1")
        args: list = []
        if line:
            sql += " AND line = ?"
            args.append(line)
        if tracking:
            sql += " AND tracking_status = ?"
            args.append(tracking)
        sql += " ORDER BY first_received"
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def set_tracking(db_path: str, prospect_id: str, status: str, *, by: str) -> None:
    """The operator moves a prospect along. Only the listed states; a person must say who."""
    if status not in TRACKING:
        raise ValueError(f"unknown tracking status {status!r}")
    if not (by or "").strip():
        raise ValueError("say who changed the status")
    con = sqlite3.connect(db_path)
    try:
        with con:
            cur = con.execute("UPDATE interest_prospects SET tracking_status = ?, updated_at = ? WHERE id = ?",
                              (status, _now(), prospect_id))
            if cur.rowcount != 1:
                raise ValueError("no such prospect")
    finally:
        con.close()
