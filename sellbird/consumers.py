"""Consumers: one record per person, a separate pipeline per business line.

This is the consumer side of the agency. A consumer is an individual who
asked for information (through a form, a call, a reply to a message they
asked for). Sellbird never starts contact with one: the business lines in
sellbird.yaml are all inbound only, and this module records and classifies,
it does not reach out.

Rules this module enforces, not just documents:

* Every record needs its provenance, the date it came in and the channel.
* Nothing is merged automatically. Two records that look like one person
  are flagged as possible duplicates; a person decides.
* A line of interest stays UNKNOWN until someone has the information to say
  which line the person wants. Sellbird never guesses it.
* Age and eligibility are pending verification by a licensed person. They
  never come from a guess, and nationality, ethnic origin or any group
  attribute is never used to segment anyone.
* Each line has its own pipeline (consumer_lines), so the four lines are
  counted and worked separately.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime

from sellbird.config import CONSUMER_ICP_MODEL
from sellbird.consumer_segments import SEGMENTS

# Where a person stands in one line. Same vocabulary for every line, kept in
# its own pipeline row, so moving someone in ACA never moves them in Medicare.
LINE_STAGES = ("received", "contacted", "appointment", "quoted", "enrolled",
               "closed_won", "closed_lost")
STAGE_LABELS = {
    "received": "Solicitud recibida", "contacted": "Contactado",
    "appointment": "Cita", "quoted": "Cotizado", "enrolled": "Inscrito",
    "closed_won": "Cerrado: inscrito", "closed_lost": "Cerrado: no",
}

# Who the person is to the agency, set by a person.
RELATIONS = ("unknown", "prospect", "client", "former_client")

# How a request arrived. Required on every record.
CHANNELS = ("form", "phone_call", "text_reply", "email_reply", "in_person",
            "import_file", "other")

# Needs a human to verify. Never filled by Sellbird.
PENDING = "pending_verification"
AGE_STATUSES = (PENDING, "verified", "not_applicable")
ELIGIBILITY_STATUSES = (PENDING, "verified_by_licensed_agent", "not_eligible")

UNKNOWN_INTEREST = "UNKNOWN"

# Classification, matching campaigns/ACA_OPEN_ENROLLMENT_2027/campaign.yaml.
STATUS_EXCLUDED = "excluded_do_not_contact"
STATUS_WITHDRAWN = "withdrawn_by_import_revert"
# A test entry, apart from the business: never segmented, nurtured or campaigned.
TEST_RECORD = "test_record"
STATUS_TEST_RECORD = "TEST_RECORD"
STATUS_MISSING_PROVENANCE = "missing_provenance"
STATUS_NEEDS_INTEREST = "needs_line_of_interest"
STATUS_NEEDS_STATE = "needs_state_verification"
STATUS_OUT_OF_MARKET = "out_of_market"
STATUS_NEEDS_AGENT = "needs_licensed_agent"


class ConsumerError(ValueError):
    """A consumer change the rules refuse."""


def _now() -> str:
    # Microseconds: two changes in the same second must keep their order.
    return datetime.now().isoformat(timespec="microseconds")


def _clean(value) -> str:
    return str(value or "").strip()


def _line_keys(config) -> list[str]:
    """The business lines a consumer can be in, from the consumer ICP."""
    icp = config.icp
    if getattr(icp, "model", "") != CONSUMER_ICP_MODEL:
        raise ConsumerError("the consumer ICP is not on: set icp.model: consumer")
    return list(icp.lines)


def check_line(config, line: str) -> str:
    """A line key the consumer ICP allows, or raise."""
    key = _clean(line).lower()
    if key not in _line_keys(config):
        raise ConsumerError(f"{line!r} is not a line in icp.lines")
    return key


def check_interest(config, line: str) -> str:
    """UNKNOWN or a line the consumer ICP allows."""
    if _clean(line) == UNKNOWN_INTEREST:
        return UNKNOWN_INTEREST
    return check_line(config, line)


def classify(row: dict, licensed_states: list[str]) -> str:
    """One status for a record, in the same order the campaign uses.

    Order matters: a do-not-contact flag wins over everything, and a missing
    provenance wins over any state or line question.
    """
    if _clean(row.get("import_status")) == "withdrawn":
        return STATUS_WITHDRAWN
    if _clean(row.get("import_status")) == TEST_RECORD:
        return STATUS_TEST_RECORD
    if int(row.get("do_not_contact") or 0):
        return STATUS_EXCLUDED
    if not _clean(row.get("provenance")) or not _clean(row.get("source_date")):
        return STATUS_MISSING_PROVENANCE
    if _clean(row.get("interest_line")) in ("", UNKNOWN_INTEREST):
        return STATUS_NEEDS_INTEREST
    state = _clean(row.get("state_verified")).upper()
    if not state:
        return STATUS_NEEDS_STATE
    if state not in {s.upper() for s in licensed_states}:
        return STATUS_OUT_OF_MARKET
    return STATUS_NEEDS_AGENT


async def create_consumer(state, config, *, source_ref: str, source_file: str,
                          source_date: str, channel: str, provenance: str,
                          full_name: str = "", phone: str = "", email: str = "",
                          request_text: str = "", state_verified: str = "",
                          zip_verified: str = "", location_verified_by: str = "",
                          raw_source: dict | None = None, source_segment: str = "") -> str:
    """Add one person. Never merges with an existing record."""
    _line_keys(config)  # the consumer ICP must be on
    if source_segment not in ("",) + SEGMENTS:
        raise ConsumerError(f"source_segment must be empty, {' or '.join(SEGMENTS)}")
    if not _clean(provenance):
        raise ConsumerError("provenance is required: where this record came from")
    if channel not in CHANNELS:
        raise ConsumerError(f"channel must be one of {', '.join(CHANNELS)}")
    if not _clean(source_date):
        raise ConsumerError("source_date is required: when the request came in")
    consumer_id = uuid.uuid4().hex
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO consumers (id, full_name, phone, email, state_verified,
               zip_verified, location_verified_by, source_ref, source_file, source_date,
               channel, provenance, request_text, raw_source, created_at, updated_at, source_segment)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (consumer_id, _clean(full_name), _clean(phone), _clean(email),
             _clean(state_verified).upper(), _clean(zip_verified),
             _clean(location_verified_by), _clean(source_ref), _clean(source_file),
             _clean(source_date), channel, _clean(provenance), _clean(request_text),
             json.dumps(raw_source or {}, ensure_ascii=False, default=str),
             _now(), _now(), source_segment))
        await db.commit()
    return consumer_id


async def set_relation(state, consumer_id: str, relation: str) -> None:
    if relation not in RELATIONS:
        raise ConsumerError(f"relation must be one of {', '.join(RELATIONS)}")
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET relation = ?, updated_at = ? WHERE id = ?",
                         (relation, _now(), consumer_id))
        await db.commit()


# Coverage a person confirmed by talking to the person. Never inferred.
COVERAGE_STATUSES = ("UNKNOWN", "aca_vigente", "otro_seguro", "sin_seguro", "no_sabe")
# A need a person identified and recorded. Never inferred.
NEEDS = ("NOT_IDENTIFIED", "ayuda_citas", "info_aca", "revision_cobertura",
         "proteccion_accidentes", "hospitalizacion", "enfermedades_especificas", "otro")
SUPPLEMENTAL_NEEDS = ("proteccion_accidentes", "hospitalizacion", "enfermedades_especificas")

# Commercial segments. Only recorded coverage or a recorded need decides them:
# never a name, phone, nationality, list origin or any indirect trait.
SEGMENT_ACA = "A"           # ACA vigente, confirmed by a person
SEGMENT_UNINSURED = "B"     # "sin seguro", confirmed by a person
SEGMENT_SUPPLEMENTAL = "C"  # supplemental protection need, recorded by a person
SEGMENT_UNSEGMENTED = "SIN_SEGMENTAR"
SEGMENT_PENDING_CONFIG = "PENDIENTE_CONFIGURACION"  # licensed_states not set: nothing is enabled


def commercial_segment(row: dict, licensed_states) -> str:
    """A, B, C, SIN_SEGMENTAR, or PENDIENTE_CONFIGURACION. Pure: reads, changes nothing.

    With no licensed states configured, no commercial segment is enabled at all.
    Order for the rest: recorded ACA, then recorded no coverage, then recorded
    supplemental need. A verified state outside the licensed list is never a segment.
    """
    if _clean(row.get("import_status")) == TEST_RECORD:
        return STATUS_TEST_RECORD
    if not [s for s in (licensed_states or []) if _clean(s)]:
        return SEGMENT_PENDING_CONFIG
    # A verified state outside the licensed list enables nothing, whatever the coverage says.
    verified = _clean(row.get("state_verified")).upper()
    if verified and verified not in {s.upper() for s in licensed_states}:
        return SEGMENT_UNSEGMENTED
    coverage = _clean(row.get("coverage_status")) or "UNKNOWN"
    need = _clean(row.get("need_identified")) or "NOT_IDENTIFIED"
    if coverage == "aca_vigente":
        return SEGMENT_ACA
    if coverage == "sin_seguro":
        return SEGMENT_UNINSURED
    if need in SUPPLEMENTAL_NEEDS:
        return SEGMENT_SUPPLEMENTAL
    return SEGMENT_UNSEGMENTED


WORK_VIEW_KEYS = ("aca_prospectos", "sin_seguro_confirmado",
                  "interes_medicare", "interes_complementario", "interes_explicito", "sin_clasificar")


def work_views(rows: list[dict], licensed_states) -> dict[str, int]:
    """Counts for the working lists. Each view needs a value a person recorded; nothing is inferred.
    Test records are left out. Pure: reads, changes nothing."""
    counts = {key: 0 for key in WORK_VIEW_KEYS}
    for row in rows:
        if _clean(row.get("import_status")) == TEST_RECORD:
            continue
        line = _clean(row.get("interest_line"))
        relation = _clean(row.get("relation"))
        coverage = _clean(row.get("coverage_status")) or "UNKNOWN"
        need = _clean(row.get("need_identified")) or "NOT_IDENTIFIED"
        topic = _clean(row.get("interest_topic")) or "NOT_IDENTIFIED"
        call = _clean(row.get("call_status")) or "none"
        if relation == "prospect" and line == "aca":
            counts["aca_prospectos"] += 1
        if coverage == "sin_seguro":
            counts["sin_seguro_confirmado"] += 1
        if line.startswith("medicare_"):
            counts["interes_medicare"] += 1
        if need in SUPPLEMENTAL_NEEDS:
            counts["interes_complementario"] += 1
        if topic != "NOT_IDENTIFIED" or call in ("requested", "scheduled"):
            counts["interes_explicito"] += 1
        if line in ("", UNKNOWN_INTEREST) or coverage == "UNKNOWN":
            counts["sin_clasificar"] += 1
    return counts


async def set_need(state, consumer_id: str, need: str, *, by: str) -> None:
    """Record the need a person identified. ``by`` names who recorded it."""
    if need not in NEEDS:
        raise ConsumerError(f"need must be one of {', '.join(NEEDS)}")
    if not _clean(by):
        raise ConsumerError("name who recorded the need")
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET need_identified = ?, updated_at = ? WHERE id = ?",
                         (need, _now(), consumer_id))
        await db.execute(
            """INSERT INTO consumer_activities (id, consumer_id, kind, note, recorded_by, created_at)
               VALUES (?,?,?,?,?,?)""",
            (uuid.uuid4().hex, consumer_id, "need", f"need recorded as {need}", _clean(by), _now()))
        await db.commit()


async def set_interest_topic(state, consumer_id: str, topic: str, *, by: str) -> None:
    """The interest a person recorded for nurturing. ``by`` names who recorded it."""
    from sellbird.nurture import INTEREST_TOPICS
    if topic not in INTEREST_TOPICS:
        raise ConsumerError(f"interest_topic must be one of {', '.join(INTEREST_TOPICS)}")
    if not _clean(by):
        raise ConsumerError("name who recorded the interest")
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET interest_topic = ?, updated_at = ? WHERE id = ?",
                         (topic, _now(), consumer_id))
        await db.commit()


async def set_call_status(state, consumer_id: str, status: str, *, by: str) -> None:
    """Call status, set by a person. Sellbird never places a call."""
    if status not in ("none", "requested", "scheduled", "done"):
        raise ConsumerError("call_status must be none, requested, scheduled or done")
    if not _clean(by):
        raise ConsumerError("name who recorded the call status")
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET call_status = ?, updated_at = ? WHERE id = ?",
                         (status, _now(), consumer_id))
        await db.commit()


def unique_people(rows: list[dict]) -> int:
    """Distinct people: records linked by a possible-duplicate group count once.

    Read-only: nothing is merged. Groups come from group_possible_duplicates.
    """
    parent: dict[str, str] = {r["id"]: r["id"] for r in rows}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    dupes = group_possible_duplicates(rows)
    for group in dupes["by_phone"] + dupes["by_name_and_phone"]:
        for other in group[1:]:
            if other in parent and group[0] in parent:
                parent[find(other)] = find(group[0])
    return len({find(r["id"]) for r in rows})


async def set_coverage(state, consumer_id: str, status: str, *, by: str) -> None:
    """Record the coverage a person confirmed. ``by`` names who recorded it."""
    if status not in COVERAGE_STATUSES:
        raise ConsumerError(f"coverage_status must be one of {', '.join(COVERAGE_STATUSES)}")
    if not _clean(by):
        raise ConsumerError("name who recorded the coverage")
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET coverage_status = ?, updated_at = ? WHERE id = ?",
                         (status, _now(), consumer_id))
        await db.execute(
            """INSERT INTO consumer_activities (id, consumer_id, kind, note, recorded_by, created_at)
               VALUES (?,?,?,?,?,?)""",
            (uuid.uuid4().hex, consumer_id, "coverage",
             f"coverage recorded as {status}", _clean(by), _now()))
        await db.commit()


async def set_interest(state, config, consumer_id: str, line: str) -> None:
    value = check_interest(config, line)
    async with state._connect() as db:
        await db.execute("UPDATE consumers SET interest_line = ?, updated_at = ? WHERE id = ?",
                         (value, _now(), consumer_id))
        await db.commit()


async def set_verification(state, consumer_id: str, *, age_status: str | None = None,
                           eligibility_status: str | None = None) -> None:
    """Record a human's check. Sellbird never sets these itself."""
    sets, args = [], []
    if age_status is not None:
        if age_status not in AGE_STATUSES:
            raise ConsumerError(f"age_status must be one of {', '.join(AGE_STATUSES)}")
        sets.append("age_status = ?")
        args.append(age_status)
    if eligibility_status is not None:
        if eligibility_status not in ELIGIBILITY_STATUSES:
            raise ConsumerError("eligibility_status must be one of "
                                + ", ".join(ELIGIBILITY_STATUSES))
        sets.append("eligibility_status = ?")
        args.append(eligibility_status)
    if not sets:
        return
    sets.append("updated_at = ?")
    args.extend([_now(), consumer_id])
    async with state._connect() as db:
        await db.execute(f"UPDATE consumers SET {', '.join(sets)} WHERE id = ?", args)
        await db.commit()


async def flag_possible_duplicate(state, consumer_id: str, other_id: str) -> None:
    """Note that two records may be one person. Merges nothing."""
    if consumer_id == other_id:
        raise ConsumerError("a record cannot be a duplicate of itself")
    async with state._connect() as db:
        await db.execute(
            "UPDATE consumers SET possible_duplicate_of = ?, updated_at = ? WHERE id = ?",
            (other_id, _now(), consumer_id))
        await db.commit()


async def move_stage(state, config, consumer_id: str, line: str, stage: str,
                     recorded_by: str = "you") -> None:
    """Move a person along one line's pipeline. Other lines are untouched."""
    key = check_line(config, line)
    if stage not in LINE_STAGES:
        raise ConsumerError(f"stage must be one of {', '.join(LINE_STAGES)}")
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO consumer_lines (consumer_id, line, stage, updated_at)
               VALUES (?,?,?,?)
               ON CONFLICT(consumer_id, line) DO UPDATE
               SET stage = excluded.stage, updated_at = excluded.updated_at""",
            (consumer_id, key, stage, _now()))
        await db.execute(
            """INSERT INTO consumer_activities (id, consumer_id, line, kind, note, recorded_by, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, consumer_id, key, "stage", f"-> {stage}", recorded_by, _now()))
        await db.commit()


async def add_activity(state, consumer_id: str, kind: str, note: str = "",
                       line: str = "", recorded_by: str = "you") -> None:
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO consumer_activities (id, consumer_id, line, kind, note, recorded_by, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, consumer_id, _clean(line), _clean(kind), _clean(note),
             recorded_by, _now()))
        await db.commit()


async def ficha(state, consumer_id: str) -> dict:
    """The record on one person: identity, status, every line's stage, and
    the history. Read-only."""
    async with state._connect() as db:
        db.row_factory = _row_factory
        async with db.execute("SELECT * FROM consumers WHERE id = ?", (consumer_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise ConsumerError("no such consumer")
        async with db.execute("SELECT line, stage, updated_at FROM consumer_lines WHERE consumer_id = ? ORDER BY line",
                              (consumer_id,)) as cur:
            lines = await cur.fetchall()
        async with db.execute("SELECT kind, line, note, recorded_by, created_at FROM consumer_activities "
                              "WHERE consumer_id = ? ORDER BY created_at, rowid", (consumer_id,)) as cur:
            history = await cur.fetchall()
        async with db.execute("SELECT line, carrier, product, premium, details, recorded_by, created_at "
                              "FROM consumer_quotes WHERE consumer_id = ? ORDER BY created_at",
                              (consumer_id,)) as cur:
            quotes = await cur.fetchall()
        async with db.execute("SELECT line, carrier, status, effective_date, recorded_by, created_at "
                              "FROM consumer_enrollments WHERE consumer_id = ? ORDER BY created_at",
                              (consumer_id,)) as cur:
            enrollments = await cur.fetchall()
    record = dict(row)
    record.pop("raw_source", None)  # kept in the database, not shown on the card
    return {
        "record": record,
        "lines": [dict(r) for r in lines],
        "history": [dict(r) for r in history],
        "quotes": [dict(r) for r in quotes],
        "enrollments": [dict(r) for r in enrollments],
    }


def _row_factory(cursor, row):
    return {col[0]: value for col, value in zip(cursor.description, row)}


async def pipeline_counts(state, config) -> dict:
    """How many people sit in each stage of each line, plus the classification
    of every record. Lines are counted separately: no person is double
    counted across them except by being in two lines at once."""
    lines = _line_keys(config)
    async with state._connect() as db:
        db.row_factory = _row_factory
        async with db.execute("SELECT * FROM consumers WHERE import_status != ?", (TEST_RECORD,)) as cur:
            records = await cur.fetchall()
        async with db.execute("SELECT line, stage, COUNT(*) AS n FROM consumer_lines cl "
                              "JOIN consumers c ON c.id = cl.consumer_id "
                              "WHERE c.import_status != ? GROUP BY line, stage", (TEST_RECORD,)) as cur:
            stage_rows = await cur.fetchall()
    by_status: dict[str, int] = {}
    interest: dict[str, int] = {key: 0 for key in [UNKNOWN_INTEREST, *lines]}
    for row in records:
        status = classify(row, list(config.icp.licensed_states))
        by_status[status] = by_status.get(status, 0) + 1
        key = row.get("interest_line") or UNKNOWN_INTEREST
        interest[key] = interest.get(key, 0) + 1
    stages: dict[str, dict[str, int]] = {key: {stage: 0 for stage in LINE_STAGES} for key in lines}
    for row in stage_rows:
        if row["line"] in stages and row["stage"] in stages[row["line"]]:
            stages[row["line"]][row["stage"]] = row["n"]
    return {"records": len(records), "by_status": by_status,
            "interest": interest, "stages": stages}


# --- Audit (read-only) --------------------------------------------------------

def normalize_phone(value) -> str:
    """Digits only, the last ten for a US number. Under seven digits is not a
    phone, so it returns '' and never groups anyone."""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) < 7:
        return ""
    return digits[-10:]


def normalize_name(value) -> str:
    """Lower case, no accents, letters only, single spaces."""
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = "".join(ch if ch.isalpha() or ch == " " else " " for ch in text)
    return " ".join(text.split())


def group_possible_duplicates(rows: list[dict]) -> dict:
    """Groups of records that may be one person. Read-only: nothing merges.

    by_phone: records sharing a normalised phone number.
    by_name_and_phone: records sharing both a normalised name and that phone.
    Each group lists record ids in the order they came in."""
    by_phone: dict[str, list[str]] = {}
    by_name_phone: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        phone = normalize_phone(row.get("phone"))
        if not phone:
            continue
        by_phone.setdefault(phone, []).append(row["id"])
        name = normalize_name(row.get("full_name"))
        if name:
            by_name_phone.setdefault((name, phone), []).append(row["id"])
    return {
        "by_phone": [ids for ids in by_phone.values() if len(ids) > 1],
        "by_name_and_phone": [ids for ids in by_name_phone.values() if len(ids) > 1],
    }


async def audit(state, config) -> dict:
    """Integrity of the CRM as it stands. Changes nothing."""
    _line_keys(config)
    async with state._connect() as db:
        db.row_factory = _row_factory
        async with db.execute("SELECT * FROM consumers ORDER BY created_at, rowid") as cur:
            rows = await cur.fetchall()
    total = len(rows)
    missing_source = sum(1 for r in rows if not _clean(r.get("source_file"))
                         or not _clean(r.get("source_ref")))
    missing_provenance = sum(1 for r in rows if not _clean(r.get("provenance")))
    # A line is set only by a person, and it should rest on a recorded request.
    # Without one the line is unsupported: UNKNOWN is the honest answer.
    interest_without_evidence = sum(
        1 for r in rows
        if _clean(r.get("interest_line")) not in ("", UNKNOWN_INTEREST)
        and not _clean(r.get("request_text"))
    )
    unknown = sum(1 for r in rows if _clean(r.get("interest_line")) in ("", UNKNOWN_INTEREST))
    dupes = group_possible_duplicates(rows)
    return {
        "records": total,
        "missing_source_file_or_ref": missing_source,
        "missing_provenance": missing_provenance,
        "interest_unknown": unknown,
        "interest_without_request_text": interest_without_evidence,
        "possible_duplicates_by_phone": len(dupes["by_phone"]),
        "possible_duplicates_by_name_and_phone": len(dupes["by_name_and_phone"]),
        "by_status": _status_counts(rows, list(config.icp.licensed_states)),
    }


def _status_counts(rows, licensed) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        status = classify(row, licensed)
        counts[status] = counts.get(status, 0) + 1
    return counts
