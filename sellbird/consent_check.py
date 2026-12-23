"""Check each contact's individual SMS consent evidence, from a CSV. Read-only.

Reads one CSV and writes three CSVs: enabled, pending and excluded. Nothing is
recorded in the database and nothing is sent. Columns (header row required):

  phone, first_name, plan, origin, consent_words, consent_date, evidence
  do_not_contact   optional: "yes" excludes the row

Rules, in order:
- an invalid phone, a Medicare plan, a do-not-contact flag, or a consent wording
  that is itself an opt-out -> excluded
- an authorisation from a clinic or office (origin "clinic") is not individual
  consent -> pending
- missing consent words, date, origin or evidence -> pending, with the missing names
- a date in the future, or not ISO (YYYY-MM-DD) -> pending
- a phone that appears twice -> both rows pending
- everything else -> enabled
"""

from __future__ import annotations

import csv
import sys
from datetime import date
from pathlib import Path

from sellbird.consent import is_stop, normalise_phone

REQUIRED = ("phone", "first_name", "plan", "origin", "consent_words", "consent_date", "evidence")
CLINIC_ORIGINS = {"clinic", "clinica", "clínica", "office", "oficina"}
OUT_COLUMNS = ("phone", "first_name", "reason", "origin", "consent_date", "evidence")


def _reason_out(row: dict) -> str:
    if normalise_phone(row["phone"]) == "":
        return "invalid phone"
    if "medicare" in row["plan"].strip().lower():
        return "Medicare plan is excluded"
    if row.get("do_not_contact", "").strip().lower() in {"yes", "si", "sí", "true", "1"}:
        return "do-not-contact flag"
    if row["consent_words"].strip() and is_stop(row["consent_words"]):
        return "consent wording is an opt-out"
    return ""


def _reason_pending(row: dict) -> str:
    if row["origin"].strip().lower() in CLINIC_ORIGINS:
        return "clinic or office authorisation is not individual consent"
    missing = [k for k in ("consent_words", "consent_date", "origin", "evidence")
               if not row[k].strip()]
    if missing:
        return "missing: " + ", ".join(missing)
    try:
        when = date.fromisoformat(row["consent_date"].strip())
    except ValueError:
        return "consent date is not YYYY-MM-DD"
    if when > date.today():
        return "consent date is in the future"
    return ""


def classify(rows: list[dict]) -> dict:
    """Split rows into enabled, pending and excluded. Each out row carries its reason."""
    counts: dict[str, int] = {}
    for r in rows:
        key = normalise_phone(r["phone"])
        counts[key] = counts.get(key, 0) + 1
    result = {"enabled": [], "pending": [], "excluded": []}
    for r in rows:
        reason = _reason_out(r)
        if reason:
            result["excluded"].append({**_pick(r), "reason": reason})
            continue
        if counts[normalise_phone(r["phone"])] > 1:
            result["pending"].append({**_pick(r), "reason": "phone appears more than once"})
            continue
        reason = _reason_pending(r)
        if reason:
            result["pending"].append({**_pick(r), "reason": reason})
        else:
            result["enabled"].append({**_pick(r), "reason": "consent evidence complete"})
    return result


def _pick(r: dict) -> dict:
    return {"phone": normalise_phone(r["phone"]) or r["phone"], "first_name": r["first_name"],
            "origin": r["origin"], "consent_date": r["consent_date"], "evidence": r["evidence"]}


def check_file(src: Path, out_dir: Path) -> dict:
    with src.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError("missing columns: " + ", ".join(missing))
        rows = [{k: (v or "") for k, v in r.items()} for r in reader]
    result = classify(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, items in result.items():
        with (out_dir / f"{name}.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=OUT_COLUMNS + ("reason",))
            w.writeheader()
            w.writerows(items)
    return {k: len(v) for k, v in result.items()}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m sellbird.consent_check <contacts.csv> <output-folder>")
        return 2
    counts = check_file(Path(argv[0]), Path(argv[1]))
    print(f"enabled {counts['enabled']} · pending {counts['pending']} · excluded {counts['excluded']}")
    print("Nothing was recorded or sent. Files written to the output folder.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
