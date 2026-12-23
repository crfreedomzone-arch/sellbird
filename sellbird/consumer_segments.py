"""Which list a consumer import came from: LIST_A or LIST_B.

The correspondence between each source file and its list lives in the local
provenance record (data/consumer_sources.json, field ``source_segment``), next
to the file's hash. This module only reads it, and fails closed: a file with no
valid list, or a sheet the record does not allow, is refused before any row is
read.

The list is provenance. It is never used for eligibility, campaigns, filters,
priority or interest, and it never sets a person's state or line.
"""

from __future__ import annotations

from sellbird.consumer_sources import SourceRefused, load_registry

SEGMENTS = ("LIST_A", "LIST_B")


def source_segment(file_name: str, sheet: str, registry: dict | None = None) -> str:
    """The list (LIST_A or LIST_B) for this file and sheet, or raise SourceRefused."""
    registry = registry if registry is not None else load_registry()
    entry = next((e for e in registry.get("sources", []) if e.get("file") == file_name), None)
    if entry is None:
        raise SourceRefused(f"{file_name!r} is not in the decision record; no list is assigned")
    segment = entry.get("source_segment", "")
    if segment not in SEGMENTS:
        raise SourceRefused(f"{file_name!r} has no valid source_segment (LIST_A or LIST_B) in the record")
    allowed = entry.get("allowed_sheets")
    if allowed and sheet not in allowed:
        raise SourceRefused(f"sheet {sheet!r} is not an allowed sheet for {file_name!r}")
    return segment
