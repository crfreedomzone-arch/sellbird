"""Consumer import, prepared but not run.

This module validates rows and builds the report. It does not read a
spreadsheet from disk and it does not write to the database: both steps
need a separate, explicit authorisation and a schema migration that is not
part of this change.

Rules:
* Every field is mapped from a named column. Nothing is guessed from a
  similar header.
* Each row keeps its origin: source file, sheet, row number, and the row as
  it arrived.
* A row without a name or a phone, without a request date, or with a channel
  outside the list is refused with a reason. It is reported, never dropped.
* Interest is never taken from the source. It stays UNKNOWN until a person
  sets it. Relation starts unknown. Age is kept only as pending verification.
* A file is only read if consumer_sources allows it (see consumer_sources.py).
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime

from sellbird.consumers import CHANNELS, UNKNOWN_INTEREST, PENDING, group_possible_duplicates, normalize_name, normalize_phone  # noqa: F401

# Fields that must be mapped to a column. name or phone: at least one.
REQUIRED = ("source_date", "channel")
OPTIONAL = ("full_name", "phone", "email", "state", "zip", "request_text", "age")
# Columns that are never kept in raw_source: identifiers with no use in the CRM.
SENSITIVE_HEADERS = frozenset({"alien number"})


class MappingError(ValueError):
    """The column mapping is incomplete or names a column that is not there."""


def validate_mapping(headers: list[str], mapping: dict[str, str]) -> dict[str, int]:
    """Check the mapping against the file's headers. Returns field -> column index.

    No header is guessed: a missing or unknown column is an error."""
    lower = {str(h).strip().lower(): i for i, h in enumerate(headers)}
    for field in REQUIRED:
        if field not in mapping:
            raise MappingError(f"required field {field!r} is not mapped")
    if "full_name" not in mapping and "phone" not in mapping:
        raise MappingError("map at least one of full_name or phone")
    indexes: dict[str, object] = {}
    for field, column in mapping.items():
        if field not in REQUIRED + OPTIONAL:
            raise MappingError(f"unknown field {field!r}")
        # "=value" sets one fixed value for every row (e.g. the file's date, or the channel).
        if str(column).startswith("="):
            indexes[field] = ("const", str(column)[1:].strip())
            continue
        # "First Name+Last Name" joins several columns with a space (for a name split in two).
        parts = [part.strip().lower() for part in str(column).split("+")]
        for key in parts:
            if key not in lower:
                raise MappingError(f"column {column!r} for {field!r} is not in the file")
        indexes[field] = lower[parts[0]] if len(parts) == 1 else [lower[k] for k in parts]
    return indexes


def raw_skip(headers: list[str]) -> frozenset:
    """Column positions that must not be kept in raw_source (see SENSITIVE_HEADERS)."""
    return frozenset(i for i, h in enumerate(headers) if str(h).strip().lower() in SENSITIVE_HEADERS)


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _date_text(value) -> str:
    if isinstance(value, (datetime, date)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return _text(value)


def validate_row(values: list, indexes: dict, *, file_name: str,
                 sheet: str, row_number: int, skip: frozenset = frozenset()) -> tuple[dict | None, str]:
    """(record, '') when the row is usable, (None, reason) when it is refused."""
    def get(field):
        i = indexes.get(field)
        if isinstance(i, tuple) and i and i[0] == "const":
            return i[1]
        if isinstance(i, list):
            return " ".join(_text(values[j]) for j in i if j < len(values) and _text(values[j]))
        return None if i is None or i >= len(values) else values[i]

    name = _text(get("full_name"))
    phone = normalize_phone(get("phone"))
    if not name and not phone:
        return None, "no name and no usable phone"
    request_date = _date_text(get("source_date"))
    if not request_date:
        return None, "no request date"
    channel = _text(get("channel")).lower().replace(" ", "_")
    if channel not in CHANNELS:
        return None, f"channel {channel!r} is not one of the allowed channels"
    record = {
        "full_name": name,
        "phone": phone or _text(get("phone")),
        "email": _text(get("email")),
        "state_verified": "",            # verified by a person later, never from the file
        "zip_verified": "",
        "interest_line": UNKNOWN_INTEREST,
        "relation": "unknown",
        "age": None,
        "age_status": PENDING,           # a value in the file is kept in raw_source only
        "eligibility_status": PENDING,
        "source_file": file_name,
        "source_sheet": sheet,
        "source_row": row_number,
        "source_date": request_date,
        "channel": channel,
        "provenance": f"{file_name} / {sheet} / row {row_number}",
        "request_text": _text(get("request_text")),
        "raw_source": {str(i): _text(v) for i, v in enumerate(values) if i not in skip},
    }
    return record, ""


def build_report(rows: list[tuple[list, int]], indexes: dict, *,
                 file_name: str, sheet: str, skip: frozenset = frozenset()) -> dict:
    """Validate every row and report. Nothing is dropped: refused rows are listed by row number."""
    accepted: list[dict] = []
    refused: list[dict] = []
    reasons: Counter = Counter()
    for values, row_number in rows:
        record, reason = validate_row(values, indexes, file_name=file_name,
                                      sheet=sheet, row_number=row_number, skip=skip)
        if record is None:
            refused.append({"row": row_number, "reason": reason})
            reasons[reason] += 1
        else:
            accepted.append(record)
    with_ids = [dict(r, id=f"{r['source_file']}#{r['source_row']}") for r in accepted]
    dupes = group_possible_duplicates(with_ids)
    return {
        "file": file_name,
        "sheet": sheet,
        "rows_read": len(rows),
        "accepted": len(accepted),
        "refused": len(refused),
        "refusal_reasons": dict(reasons),
        "refused_rows": refused,
        "possible_duplicates_by_phone": len(dupes["by_phone"]),
        "possible_duplicates_by_name_and_phone": len(dupes["by_name_and_phone"]),
        "interest_taken_from_source": 0,
        "records": accepted,
    }


# --- Reading, staging, committing and reverting --------------------------------
# Everything below runs only when called. Nothing calls it on import, so the
# CLI and the dashboard stay unchanged until a person starts an import.

import hashlib
import json
import re
import uuid
from pathlib import Path

from sellbird import consumers as C
from sellbird.consumer_segments import source_segment
from sellbird.consumer_sources import check_import, load_registry


class ImportError_(ValueError):
    """An import step the rules refuse."""


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_sheet(path: Path, sheet: str) -> tuple[list[str], list[tuple[list, int]]]:
    """Headers and (values, sheet row number) for every row after the first.

    Read-only: the workbook is opened for reading and never saved. Row 1 is
    the header row; data starts at row 2, so the numbers match Excel's."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            raise ImportError_(f"sheet {sheet!r} is not in {path.name}")
        ws = wb[sheet]
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        raise ImportError_(f"sheet {sheet!r} is empty")
    headers = ["" if h is None else str(h) for h in rows[0]]
    data = [(list(values), number) for number, values in enumerate(rows[1:], start=2)]
    return headers, data


PHONE_SHAPE = re.compile(r"^\(?\d{3}\)?[-\s]?\d{3}-?\d{4}$")
TWO_LAYOUT_HEADERS = ["name", "phone", "client_number", "birth_date", "code", "status", "layout", "original_row"]


def _looks_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not PHONE_SHAPE.match(value.strip())


def read_two_layouts(path: Path, sheet: str) -> tuple[list[str], list[tuple[list, int]]]:
    """A sheet with no header row and two row layouts (LIST_B).

    Layout A: first cell blank, then client number, name, phone, birth date, code, status.
    Layout B: client number, name, phone, birth date, code, status (no blank first cell).
    Anything else is kept as 'unrecognised' and refused later for having no name or phone.
    Row numbers are the sheet's own, starting at 1, because there is no header row."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in wb.sheetnames:
            raise ImportError_(f"sheet {sheet!r} is not in {path.name}")
        rows = list(wb[sheet].iter_rows(values_only=True))
    finally:
        wb.close()
    data = []
    for number, row in enumerate(rows, start=1):
        vals = list(row)
        def cell(i):
            return vals[i] if i < len(vals) else None
        if cell(0) in (None, "") and _looks_text(cell(2)) and isinstance(cell(3), str) and PHONE_SHAPE.match(cell(3).strip()):
            layout, canon = "A", [cell(2), cell(3), cell(1), cell(4), cell(5), cell(6)]
        elif cell(0) not in (None, "") and _looks_text(cell(1)) and isinstance(cell(2), str) and PHONE_SHAPE.match(cell(2).strip()):
            layout, canon = "B", [cell(1), cell(2), cell(0), cell(3), cell(4), cell(5)]
        else:
            layout, canon = "unrecognised", ["", "", "", "", "", ""]
        canon = ["" if v is None else (v if isinstance(v, str) else str(v)) for v in canon]
        original = json.dumps(["" if v is None else str(v) for v in vals], ensure_ascii=False)
        data.append((canon + [layout, original], number))
    if not data:
        raise ImportError_(f"sheet {sheet!r} is empty")
    return list(TWO_LAYOUT_HEADERS), data


def preview_import(path: Path, sheet: str, mapping: dict, *,
                   role: str = "original", registry: dict | None = None) -> dict:
    """Read and validate one sheet, touching no database. The dry run.

    Returns the report with its records left out. Raises if the record does
    not allow the file, or if the mapping or the sheet is wrong."""
    path = Path(path)
    sha = file_sha256(path)
    registry = registry if registry is not None else load_registry()
    entry = check_import(path.name, sha, role=role, registry=registry)
    if entry.get("layout") == "two_layouts_no_header":
        headers, rows = read_two_layouts(path, sheet)
    else:
        headers, rows = read_sheet(path, sheet)
    indexes = validate_mapping(headers, mapping)
    report = build_report(rows, indexes, file_name=path.name, sheet=sheet, skip=raw_skip(headers))
    report["sha256"] = sha
    return report


async def stage_import(state, path: Path, sheet: str, mapping: dict, *,
                       role: str = "original", registry: dict | None = None) -> dict:
    """Read, validate and stage one sheet. Writes to staging only, never to
    consumers. Returns the batch id and its report counts."""
    path = Path(path)
    registry = registry if registry is not None else load_registry()
    # The list is fixed by the record before any row is read: no list, no import.
    source_segment(path.name, sheet, registry)
    report = preview_import(path, sheet, mapping, role=role, registry=registry)
    sha = report["sha256"]
    batch_id = uuid.uuid4().hex
    accepted_rows = {r["source_row"]: r for r in report["records"]}
    async with state._connect() as db:
        await db.execute(
            """INSERT INTO import_batches (id, file_name, file_sha256, sheet, rows_read,
               accepted, refused, status, report_json, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (batch_id, path.name, sha, sheet, report["rows_read"], report["accepted"],
             report["refused"], "staged",
             json.dumps({k: v for k, v in report.items() if k != "records"}, ensure_ascii=False),
             C._now()))
        for number, record in accepted_rows.items():
            await db.execute(
                "INSERT INTO import_staging (batch_id, source_row, status, reason, record_json) VALUES (?,?,?,?,?)",
                (batch_id, number, "accepted", "",
                 json.dumps(record, ensure_ascii=False, default=str)))
        for refusal in report["refused_rows"]:
            await db.execute(
                "INSERT INTO import_staging (batch_id, source_row, status, reason, record_json) VALUES (?,?,?,?,?)",
                (batch_id, refusal["row"], "refused", refusal["reason"], "{}"))
        await db.commit()
    return {"batch_id": batch_id, "file": path.name, "sheet": sheet, "sha256": sha,
            **{k: report[k] for k in ("rows_read", "accepted", "refused", "refusal_reasons",
                                      "possible_duplicates_by_phone",
                                      "possible_duplicates_by_name_and_phone")}}


async def commit_import(state, config, batch_id: str, *, registry: dict | None = None) -> int:
    """Write the staged, accepted rows as consumer records, in one transaction.
    A batch can be committed once."""
    C._line_keys(config)
    registry = registry if registry is not None else load_registry()
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,)) as cur:
            batch = await cur.fetchone()
        if batch is None:
            raise ImportError_("no such batch")
        if batch["status"] != "staged":
            raise ImportError_(f"batch is {batch['status']}; only a staged batch can be committed")
        # Checked again at commit: a record changed since staging refuses the batch.
        segment = source_segment(batch["file_name"], batch["sheet"], registry)
        async with db.execute("SELECT source_row, record_json FROM import_staging WHERE batch_id = ? AND status = 'accepted' ORDER BY source_row",
                              (batch_id,)) as cur:
            staged = await cur.fetchall()
        now = C._now()
        for row in staged:
            rec = json.loads(row["record_json"])
            await db.execute(
                """INSERT INTO consumers (id, full_name, phone, email, state_verified, zip_verified,
                   interest_line, relation, age, age_status, eligibility_status,
                   source_ref, source_file, source_sheet, source_row, source_date, channel,
                   provenance, request_text, raw_source, import_batch_id, import_status,
                   created_at, updated_at, source_segment)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, rec["full_name"], rec["phone"], rec["email"], "", "",
                 UNKNOWN_INTEREST, "unknown", None, PENDING, PENDING,
                 f"{rec['source_sheet']}#{rec['source_row']}", rec["source_file"],
                 rec["source_sheet"], rec["source_row"], rec["source_date"], rec["channel"],
                 rec["provenance"], rec["request_text"], json.dumps(rec["raw_source"], ensure_ascii=False),
                 batch_id, "active", now, now, segment))
        await db.execute("UPDATE import_batches SET status = 'committed', committed_at = ? WHERE id = ?",
                         (now, batch_id))
        await db.commit()
    return len(staged)


async def revert_import(state, batch_id: str, *, by: str) -> int:
    """Withdraw every record of a committed batch. Nothing is deleted: the
    rows stay, marked withdrawn, with their origin intact."""
    if not by or not by.strip():
        raise ImportError_("a person must say who reverts the import")
    async with state._connect() as db:
        db.row_factory = C._row_factory
        async with db.execute("SELECT status FROM import_batches WHERE id = ?", (batch_id,)) as cur:
            batch = await cur.fetchone()
        if batch is None:
            raise ImportError_("no such batch")
        if batch["status"] != "committed":
            raise ImportError_(f"batch is {batch['status']}; only a committed batch can be reverted")
        cur = await db.execute(
            "UPDATE consumers SET import_status = 'withdrawn', updated_at = ? WHERE import_batch_id = ? AND import_status = 'active'",
            (C._now(), batch_id))
        withdrawn = cur.rowcount
        await db.execute(
            "UPDATE import_batches SET status = 'reverted', reverted_at = ?, reverted_by = ? WHERE id = ?",
            (C._now(), by.strip(), batch_id))
        await db.commit()
    return withdrawn
