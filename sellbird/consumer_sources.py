"""Which source spreadsheets a consumer import may read.

The decision record lives in data/consumer_sources.json (git-ignored). It is
written by a person, never by Sellbird. This module only reads it and refuses
any import that the record does not allow. It reads no spreadsheet itself.

Rules:
* A file that is not in the record is refused. Nothing is matched by a
  similar name.
* An original is allowed only if its SHA-256 matches the recorded one.
* A frozen copy marked not_valid_for_import is refused.
* A source marked blocked is refused.
"""

from __future__ import annotations

import json
from pathlib import Path

from sellbird.paths import PROJECT_ROOT

REGISTRY_PATH = Path(PROJECT_ROOT) / "data" / "consumer_sources.json"
ALLOWED_IMPORT_STATUSES = ("pending_authorisation", "authorised")


class SourceRefused(ValueError):
    """The record does not allow this file to be imported."""


def load_registry(path: Path | str | None = None) -> dict:
    path = Path(path) if path else REGISTRY_PATH
    if not path.exists():
        raise SourceRefused(f"no source decision record at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def check_import(file_name: str, sha256: str, *, role: str = "original",
                 registry: dict | None = None) -> dict:
    """Return the record entry if this file may be imported, else raise.

    role is "original" or "copy". A copy is only ever checked against its
    own refusal: a copy is never allowed as a source in this module."""
    if role not in ("original", "copy"):
        raise SourceRefused("role must be 'original' or 'copy'")
    registry = registry if registry is not None else load_registry()
    entries = {entry["file"]: entry for entry in registry.get("sources", [])}
    entry = entries.get(file_name)
    if entry is None:
        raise SourceRefused(f"{file_name!r} is not in the decision record; it is not substituted by a similar name")
    if entry.get("import_status") not in ALLOWED_IMPORT_STATUSES:
        raise SourceRefused(f"{file_name!r} is {entry.get('import_status')}; import refused")
    if role == "copy":
        if entry.get("copy_status") == "not_valid_for_import":
            raise SourceRefused(f"the frozen copy of {file_name!r} is not valid for import")
        if not entry.get("frozen_copy_sha256"):
            raise SourceRefused(f"no frozen copy is recorded for {file_name!r}")
        expected = entry["frozen_copy_sha256"]
    else:
        expected = entry["original_sha256"]
    if str(sha256).lower() != str(expected).lower():
        raise SourceRefused(f"SHA-256 of {file_name!r} does not match the recorded {role}")
    return entry
