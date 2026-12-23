"""Progress of the project, from one local file. Read-only: nothing here changes work.

A task counts as done only with evidence (a commit, a test run, or a written
check). A branch or a file is not evidence. A task is listed in one area only, so
hours are never counted twice. Hours are estimates; no hours worked are claimed
unless the file records them with a source.

File: data/internal/project_progress.json (git-ignored). Shape:
  {"updated": "YYYY-MM-DD", "tasks": [{"id", "area", "title", "status",
   "hours", "confidence", "depends_on", "manual", "external", "blocked_by",
   "unblock", "evidence"}]}
"""

from __future__ import annotations

import json
from pathlib import Path

AREAS = [
    "SMS integration and Twilio",
    "Consent and compliance",
    "Prospect base and segments",
    "Security, STOP and opt-outs",
    "Campaign content",
    "Tests and launch readiness",
    "HP server and sync",
]
STATUSES = ("done", "pending", "blocked")
CONFIDENCE = ("high", "medium", "low")
# Scenario multipliers over the remaining estimate. These are assumptions, not data.
SCENARIOS = {"optimistic": 0.7, "realistic": 1.0, "conservative": 1.5}


class ProgressError(ValueError):
    pass


def load(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        raise ProgressError("'tasks' must be a list")
    seen = set()
    for t in tasks:
        for key in ("id", "area", "title", "status", "hours", "confidence"):
            if key not in t:
                raise ProgressError(f"task {t.get('id', '?')}: missing '{key}'")
        if t["id"] in seen:
            raise ProgressError(f"task {t['id']}: listed twice (count each task once)")
        seen.add(t["id"])
        if t["area"] not in AREAS:
            raise ProgressError(f"task {t['id']}: unknown area")
        if t["status"] not in STATUSES:
            raise ProgressError(f"task {t['id']}: unknown status")
        if t["confidence"] not in CONFIDENCE:
            raise ProgressError(f"task {t['id']}: unknown confidence")
        if not isinstance(t["hours"], (int, float)) or t["hours"] < 0:
            raise ProgressError(f"task {t['id']}: hours must be a number of 0 or more")
    return data


def summarise(data: dict) -> dict:
    """Counts, percentages, remaining hours per area and the three scenarios."""
    tasks = data["tasks"]
    unverified = []
    effective = []
    for t in tasks:
        status = t["status"]
        if status == "done" and not str(t.get("evidence", "")).strip():
            unverified.append(t["id"])
            status = "pending"          # no evidence, so not done
        effective.append({**t, "status": status})

    done = [t for t in effective if t["status"] == "done"]
    pending = [t for t in effective if t["status"] == "pending"]
    blocked = [t for t in effective if t["status"] == "blocked"]
    total_hours = sum(t["hours"] for t in effective)
    done_hours = sum(t["hours"] for t in done)
    pending_hours = sum(t["hours"] for t in pending)
    blocked_hours = sum(t["hours"] for t in blocked)
    # Remaining work includes blocked tasks: they still need the hours, once unblocked.
    remaining = pending_hours + blocked_hours

    areas = {}
    for name in AREAS:
        mine = [t for t in effective if t["area"] == name]
        areas[name] = {
            "done": sum(t["status"] == "done" for t in mine),
            "pending": sum(t["status"] == "pending" for t in mine),
            "blocked": sum(t["status"] == "blocked" for t in mine),
            "remaining_hours": round(sum(t["hours"] for t in mine if t["status"] in ("pending", "blocked")), 1),
            "blocked_hours": round(sum(t["hours"] for t in mine if t["status"] == "blocked"), 1),
        }

    open_tasks = pending + blocked
    levels = {t["confidence"] for t in open_tasks}
    confidence = "low" if "low" in levels else "medium" if "medium" in levels else "high"
    if not open_tasks:
        confidence = "high"

    return {
        "percent_done": round(100 * done_hours / total_hours, 1) if total_hours else 0.0,
        "done": len(done), "pending": len(pending), "blocked": len(blocked),
        "remaining_hours": round(remaining, 1),
        "pending_hours": round(pending_hours, 1),
        "blocked_hours": round(blocked_hours, 1),
        "waiting_note": "Waiting time (approvals, provider replies) is not counted as work hours. "
                        "A blocked task counts only the work it needs after it is unblocked.",
        "scenarios": {k: round(remaining * m, 1) for k, m in SCENARIOS.items()},
        "blocked_tasks": [{"id": t["id"], "title": t["title"], "hours": t["hours"],
                           "blocked_by": t.get("blocked_by", ""), "unblock": t.get("unblock", "")}
                          for t in blocked],
        "areas": areas,
        "confidence": confidence,
        "completion_date": None,        # needs real hours worked; none are recorded here
        "unverified_done": unverified,
        "updated": data.get("updated", ""),
    }
