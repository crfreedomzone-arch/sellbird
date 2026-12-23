"""EXECUTION CONTROL CENTER: read-only aggregation. Temporary folders and fictional data only."""

import json
import subprocess

import pytest

from sellbird import control_center as cc

AREA = "Consent and compliance"


def _tracking(tmp_path, tasks):
    path = tmp_path / "project_progress.json"
    path.write_text(json.dumps({"updated": "2026-12-22", "tasks": tasks}), encoding="utf-8")
    return path


def _task(tid, status, hours, **extra):
    base = {"id": tid, "area": AREA, "title": f"task {tid}", "status": status,
            "hours": hours, "confidence": "high"}
    base.update(extra)
    return base


def test_missing_tracking_file_is_reported_not_invented(tmp_path):
    view = cc.progress_view(tmp_path / "absent.json")
    assert view["missing"] is True


def test_percent_and_remaining_hours_come_from_the_file(tmp_path):
    path = _tracking(tmp_path, [
        _task("T1", "done", 4, evidence="commit abc"),
        _task("T2", "pending", 6),
        _task("T3", "blocked", 2, blocked_by="provider reply", unblock="reply arrives", external=True),
    ])
    summary = cc.progress_view(path)["summary"]
    assert summary["percent_done"] == pytest.approx(33.3, abs=0.1)     # 4 of 12 hours
    assert summary["remaining_hours"] == 8                              # pending 6 + blocked 2
    assert summary["blocked_hours"] == 2
    assert summary["pending_hours"] == 6
    assert summary["scenarios"] == {"optimistic": 5.6, "realistic": 8.0, "conservative": 12.0}


def test_a_done_task_without_evidence_is_not_counted_as_done(tmp_path):
    path = _tracking(tmp_path, [_task("T1", "done", 5), _task("T2", "pending", 5)])
    summary = cc.progress_view(path)["summary"]
    assert summary["done"] == 0
    assert summary["percent_done"] == 0.0
    assert summary["unverified_done"] == ["T1"]


def test_external_dependencies_are_listed_and_not_chosen_as_next(tmp_path):
    path = _tracking(tmp_path, [
        _task("T1", "done", 1, evidence="ok"),
        _task("E1", "pending", 3, external=True, blocked_by="provider", unblock="account"),
        _task("T2", "pending", 2),
    ])
    view = cc.progress_view(path)
    assert [e["id"] for e in view["external"]] == ["E1"]
    assert view["next"]["id"] == "T2"


def test_current_and_last_done_are_shown_only_when_recorded(tmp_path):
    path = _tracking(tmp_path, [
        _task("T1", "done", 1, evidence="commit a"),
        _task("T2", "pending", 2, in_progress=True),
    ])
    view = cc.progress_view(path)
    assert view["current"]["id"] == "T2"
    assert view["last_done"]["id"] == "T1"
    bare = cc.progress_view(_tracking(tmp_path, [_task("T9", "pending", 1)]))
    assert bare["current"] is None


def test_an_invalid_tracking_file_is_an_error_not_a_guess(tmp_path):
    path = _tracking(tmp_path, [_task("T1", "pending", 1), _task("T1", "pending", 1)])
    assert "listed twice" in cc.progress_view(path)["error"]


def test_audit_verdicts_come_only_from_the_reviewer_text(tmp_path):
    docs = tmp_path / "docs"
    (docs / "audit_history").mkdir(parents=True)
    (docs / "audit_handoff.md").write_text(
        "# Audit package AUD-2026-12-23-002\n\n## Reviewer verdict\nPending. Written only by the reviewer.\n",
        encoding="utf-8")
    (docs / "audit_history" / "AUD-2026-12-23-001.md").write_text(
        "# Audit handoff\n\n## Reviewer verdict\nRECOMMEND: accept decision 1.\n", encoding="utf-8")
    view = cc.audits_view(docs)
    by_id = {a["id"]: a for a in view["audits"]}
    assert by_id["AUD-2026-12-23-002"]["verdict"] == "pending"
    assert by_id["AUD-2026-12-23-001"]["verdict"] == "reviewed"
    assert all(a["approved"] is False for a in view["audits"])
    assert view["pending_observations"] == 1


def test_no_tests_recorded_is_reported(tmp_path):
    assert cc.tests_view(tmp_path)["missing"] is True


def test_the_test_summary_and_failures_are_read_from_the_recorded_run(tmp_path):
    (tmp_path / "last_test_run.txt").write_text(
        "FAILED tests/test_x.py::test_one - boom\n"
        "=== 1 failed, 648 passed, 10 skipped in 9.00s ===\n", encoding="utf-8")
    view = cc.tests_view(tmp_path)
    assert view["summary"] == "1 failed, 648 passed, 10 skipped in 9.00s"
    assert view["failed"] == ["tests/test_x.py::test_one"]


def test_history_reads_branches_and_commits(tmp_path):
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "PATH": __import__("os").environ["PATH"]}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True, env=env)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=tmp_path, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "First change"], cwd=tmp_path, check=True, env=env)
    view = cc.history_view(tmp_path)
    assert any(b["branch"] == "main" for b in view["branches"])
    assert view["recent"][0]["subject"] == "First change"


def test_build_reads_everything_and_writes_nothing(tmp_path):
    data = tmp_path / "data" / "internal"
    data.mkdir(parents=True)
    _tracking(data, [_task("T1", "pending", 1)])
    (tmp_path / "docs").mkdir()
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    view = cc.build(tmp_path)
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert before == after
    assert set(view) == {"progress", "audits", "tests", "history"}
    assert view["progress"]["summary"]["remaining_hours"] == 1
