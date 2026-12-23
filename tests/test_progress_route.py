"""The progress route: reads a local file, never writes, reports a missing or broken file."""

import asyncio
import json

from sellbird import dashboard


def _call(root):
    dashboard_root = dashboard.PROJECT_ROOT
    dashboard.PROJECT_ROOT = root
    try:
        return asyncio.run(dashboard.get_progress())
    finally:
        dashboard.PROJECT_ROOT = dashboard_root


def test_missing_file_is_reported_not_invented(tmp_path):
    assert _call(tmp_path) == {"missing": True}


def test_a_file_is_summarised_and_not_changed(tmp_path):
    folder = tmp_path / "data" / "internal"
    folder.mkdir(parents=True)
    path = folder / "project_progress.json"
    original = {"updated": "2026-12-22", "tasks": [
        {"id": "A", "area": "Tests and launch readiness", "title": "t", "status": "pending",
         "hours": 4, "confidence": "medium"}]}
    path.write_text(json.dumps(original), encoding="utf-8")
    before = path.read_bytes()
    result = _call(tmp_path)
    assert result["remaining_hours"] == 4 and result["pending"] == 1
    assert path.read_bytes() == before


def test_a_broken_file_is_reported(tmp_path):
    folder = tmp_path / "data" / "internal"
    folder.mkdir(parents=True)
    (folder / "project_progress.json").write_text(json.dumps({"tasks": "nope"}), encoding="utf-8")
    assert "must be a list" in _call(tmp_path)["error"]
