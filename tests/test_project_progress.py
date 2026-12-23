"""Project progress: evidence rules, no double counting, scenarios. Fictional tasks only."""

import json

import pytest

from sellbird import project_progress as pp


def _write(tmp_path, tasks):
    p = tmp_path / "progress.json"
    p.write_text(json.dumps({"updated": "2026-12-22", "tasks": tasks}), encoding="utf-8")
    return p


def _t(**kw):
    base = {"id": "X1", "area": pp.AREAS[0], "title": "task", "status": "pending",
            "hours": 4, "confidence": "medium"}
    base.update(kw)
    return base


def test_a_done_task_without_evidence_is_not_done(tmp_path):
    s = pp.summarise(pp.load(_write(tmp_path, [_t(id="A", status="done", hours=4)])))
    assert s["done"] == 0 and s["pending"] == 1
    assert s["unverified_done"] == ["A"]


def test_a_done_task_with_evidence_counts_as_done(tmp_path):
    s = pp.summarise(pp.load(_write(tmp_path, [_t(id="A", status="done", hours=4, evidence="commit abc")])))
    assert s["done"] == 1 and s["percent_done"] == 100.0


def test_blocked_hours_stay_in_the_remaining_estimate(tmp_path):
    tasks = [_t(id="A", status="pending", hours=4), _t(id="B", status="blocked", hours=6,
                                                         blocked_by="owner", unblock="owner decides")]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["remaining_hours"] == 10
    assert s["pending_hours"] == 4 and s["blocked_hours"] == 6


def test_blocked_tasks_are_listed_separately_with_their_hours(tmp_path):
    tasks = [_t(id="A", status="pending", hours=4),
             _t(id="B", status="blocked", hours=6, blocked_by="provider account", unblock="owner adds credentials")]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["blocked_tasks"] == [{"id": "B", "title": "task", "hours": 6,
                                   "blocked_by": "provider account", "unblock": "owner adds credentials"}]


def test_each_blocked_task_is_counted_once_in_its_area(tmp_path):
    tasks = [_t(id="A", status="blocked", hours=6, area=pp.AREAS[2])]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["areas"][pp.AREAS[2]]["remaining_hours"] == 6
    assert s["areas"][pp.AREAS[2]]["blocked_hours"] == 6
    assert s["remaining_hours"] == 6


def test_done_hours_never_enter_the_remaining_estimate(tmp_path):
    tasks = [_t(id="A", status="done", hours=5, evidence="commit abc"),
             _t(id="B", status="blocked", hours=2, blocked_by="owner", unblock="decide")]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["remaining_hours"] == 2


def test_the_waiting_time_is_not_counted_as_work(tmp_path):
    tasks = [_t(id="A", status="blocked", hours=0, blocked_by="owner approval", unblock="approve")]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["remaining_hours"] == 0
    assert "not counted as work hours" in s["waiting_note"]


def test_scenarios_are_multipliers_of_the_remaining_hours(tmp_path):
    s = pp.summarise(pp.load(_write(tmp_path, [_t(id="A", hours=10)])))
    assert s["scenarios"] == {"optimistic": 7.0, "realistic": 10.0, "conservative": 15.0}


def test_scenarios_cover_blocked_work_too(tmp_path):
    tasks = [_t(id="A", status="pending", hours=4), _t(id="B", status="blocked", hours=6,
                                                         blocked_by="owner", unblock="decide")]
    s = pp.summarise(pp.load(_write(tmp_path, tasks)))
    assert s["scenarios"] == {"optimistic": 7.0, "realistic": 10.0, "conservative": 15.0}


def test_completion_date_is_not_invented(tmp_path):
    assert pp.summarise(pp.load(_write(tmp_path, [_t(id="A")])))["completion_date"] is None


def test_a_task_listed_twice_is_refused(tmp_path):
    with pytest.raises(pp.ProgressError, match="listed twice"):
        pp.load(_write(tmp_path, [_t(id="A"), _t(id="A")]))


def test_an_unknown_area_or_status_is_refused(tmp_path):
    with pytest.raises(pp.ProgressError):
        pp.load(_write(tmp_path, [_t(id="A", area="Otra")]))
    with pytest.raises(pp.ProgressError):
        pp.load(_write(tmp_path, [_t(id="A", status="finished")]))


def test_confidence_is_the_lowest_among_pending_tasks(tmp_path):
    tasks = [_t(id="A", confidence="high"), _t(id="B", confidence="low")]
    assert pp.summarise(pp.load(_write(tmp_path, tasks)))["confidence"] == "low"


def test_the_real_seed_file_loads_and_summarises(tmp_path):
    seed = pp.Path("C:/Users/carlo/sellbird/data/internal/project_progress.json")
    if not seed.exists():
        pytest.skip("progress file is local and git-ignored")
    s = pp.summarise(pp.load(seed))
    assert s["unverified_done"] == []
    assert s["done"] >= 1
