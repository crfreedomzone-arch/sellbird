"""EXECUTION CONTROL CENTER: one read-only view of where the project stands.

Every figure comes from a source that can be checked:

- progress: the tracking file (data/internal/project_progress.json), via project_progress;
- audits: docs/audit_handoff.md and docs/audit_history/*.md, as written by the auditor tool;
- tests: data/internal/last_test_run.txt, when a test run wrote one (not invented here);
- history: git branch heads and recent commits, read with git.

When a source is missing the panel says so. Nothing here changes work, writes a
tracking value, or contacts a service.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from sellbird import project_progress

# The id must sit on the same line as the heading; a bare "# Audit handoff" uses the file name.
AUDIT_HEADER = re.compile(r"^# Audit (?:package|handoff)[ \t]*(\S*)", re.MULTILINE)
SUMMARY_LINE = re.compile(r"(\d+ (?:passed|failed)[^\n]*)")


def _git(repo: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True,
                                encoding="utf-8", errors="replace", timeout=20)
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def progress_view(path: Path) -> dict:
    if not Path(path).exists():
        return {"missing": True, "note": "No tracking file yet. Create it; nothing is invented."}
    try:
        data = project_progress.load(Path(path))
    except (ValueError, OSError) as error:
        return {"error": str(error)}
    summary = project_progress.summarise(data)
    tasks = [{**t, "status": "pending" if (t["status"] == "done" and not str(t.get("evidence", "")).strip())
              else t["status"]} for t in data["tasks"]]
    current = next((t for t in tasks if t.get("in_progress")), None)
    last_done = next((t for t in reversed(tasks) if t["status"] == "done"), None)
    next_up = next((t for t in tasks if t["status"] == "pending" and not t.get("external")), None)
    external = [{"id": t["id"], "title": t["title"], "blocked_by": t.get("blocked_by", ""),
                 "unblock": t.get("unblock", "")} for t in tasks if t.get("external") or t.get("blocked_by")]
    return {
        "summary": summary,
        "current": _brief(current),
        "last_done": _brief(last_done),
        "next": _brief(next_up),
        "modules": summary["areas"],
        "external": external,
    }


def _brief(task):
    if not task:
        return None
    return {"id": task["id"], "title": task["title"], "area": task["area"],
            "hours": task["hours"], "evidence": task.get("evidence", "")}


def audits_view(docs: Path) -> dict:
    """Every audit package in docs/audit_handoff.md and docs/audit_history/. Verdicts come only
    from the text the reviewer wrote; a missing verdict shows as pending."""
    found = []
    paths = [Path(docs) / "audit_handoff.md", *sorted((Path(docs) / "audit_history").glob("*.md"))]
    for path in paths:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        match = AUDIT_HEADER.search(text)
        audit_id = (match.group(1) if match else "") or path.stem
        verdict = "pending"
        tail = text.split("## Reviewer verdict", 1)
        if len(tail) == 2:
            body = tail[1].strip()
            if body and not body.lower().startswith("pending"):
                verdict = "reviewed"
        found.append({"id": audit_id, "file": path.name, "verdict": verdict,
                      "approved": False})          # an audit never approves itself
    pending = [a for a in found if a["verdict"] == "pending"]
    return {"audits": found, "pending_observations": len(pending)}


def tests_view(data_dir: Path) -> dict:
    path = Path(data_dir) / "last_test_run.txt"
    if not path.exists():
        return {"missing": True, "note": "No test run recorded yet."}
    text = path.read_text(encoding="utf-8", errors="replace")
    match = SUMMARY_LINE.findall(text)
    summary = match[-1].strip("= ") if match else "no summary line found"
    failed = re.findall(r"^FAILED (\S+)", text, re.MULTILINE)
    return {"summary": summary, "failed": failed[:50], "file": path.name}


def history_view(repo: Path, limit: int = 15) -> dict:
    heads = _git(repo, "for-each-ref", "--format=%(refname:short)|%(objectname:short)|%(committerdate:short)|%(subject)",
                 "refs/heads")
    log = _git(repo, "log", "--all", f"-n{int(limit)}", "--format=%h|%ad|%s", "--date=short")
    branches = [dict(zip(("branch", "commit", "date", "subject"), line.split("|", 3)))
                for line in heads.splitlines() if line.count("|") >= 3]
    commits = [dict(zip(("commit", "date", "subject"), line.split("|", 2)))
               for line in log.splitlines() if line.count("|") >= 2]
    return {"branches": branches, "recent": commits}


def build(project_root: Path, progress_path: Path | None = None) -> dict:
    root = Path(project_root)
    data_dir = root / "data" / "internal"
    return {
        "progress": progress_view(progress_path or data_dir / "project_progress.json"),
        "audits": audits_view(root / "docs"),
        "tests": tests_view(data_dir),
        "history": history_view(root),
    }
