"""Strict-TDD tests for Phase 6 audit replay harness (audit_replay.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agency.forge.audit_replay import AuditReplayReport, ReplayTaskResult, run_audit_replay
from agency.forge.gold_set import GoldSet, GoldTask

OWNER = "Jane Doe"
FIXED_NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _gold_set(owner: str = OWNER) -> GoldSet:
    return GoldSet(
        set_id="audit-gold-v1",
        owner=owner,
        tasks=(
            GoldTask(task_id="t1", prompt="p1", expected="e1"),
            GoldTask(task_id="t2", prompt="p2", expected="e2"),
        ),
        version=1,
    )


def test_runner_replay_pass_for_all_tasks() -> None:
    observed = {"t1": "e1", "t2": "e2"}

    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: observed[task_id],
        now=FIXED_NOW,
    )

    assert report.gate == "PASS"
    assert report.owner == OWNER
    assert report.at == FIXED_NOW
    assert report.report_id
    assert [task.task_id for task in report.tasks] == ["t1", "t2"]
    assert all(task.gate == "PASS" for task in report.tasks)
    assert all(task.expected == task.observed for task in report.tasks)
    assert report.drift == ()
    assert "not_a_human_quarterly_review" in report.caveats


def test_failing_task_creates_drift_and_fail() -> None:
    observed = {"t1": "e1", "t2": "WRONG"}

    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: observed[task_id],
        now=FIXED_NOW,
    )

    by_id = {task.task_id: task for task in report.tasks}
    assert report.gate == "FAIL"
    assert by_id["t1"].gate == "PASS"
    assert by_id["t2"].gate == "FAIL"
    assert by_id["t2"].observed == "WRONG"
    assert report.drift == ("t2",)


def test_no_runner_fails_closed() -> None:
    report = run_audit_replay(_gold_set(), owner=OWNER, now=FIXED_NOW)

    assert report.gate == "FAIL"
    assert all(task.gate == "FAIL" for task in report.tasks)
    assert all(task.evidence_ref == "runner_unavailable" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)
    assert report.drift == ("t1", "t2")
    assert "not_replayed" in report.caveats


@pytest.mark.parametrize("bad_owner", ["", "  ", "admin", "owner", "bot", "ci"])
def test_generic_owner_rejected(bad_owner: str) -> None:
    with pytest.raises(ValueError):
        run_audit_replay(_gold_set(), owner=bad_owner, runner=lambda _: "", now=FIXED_NOW)


def test_owner_mismatch_rejected() -> None:
    with pytest.raises(ValueError, match="gold set owner"):
        run_audit_replay(
            _gold_set(owner="John Smith"),
            owner=OWNER,
            runner=lambda _: "",
            now=FIXED_NOW,
        )


def test_gold_set_unchanged_after_replay() -> None:
    gold_set = _gold_set()
    before = gold_set.model_dump_json()

    report = run_audit_replay(gold_set, owner=OWNER, runner=lambda task_id: "WRONG", now=FIXED_NOW)

    assert gold_set.model_dump_json() == before
    assert report.gate == "FAIL"


def test_observed_secrets_are_redacted() -> None:
    report = run_audit_replay(
        _gold_set(), owner=OWNER, runner=lambda _: "sk-abcdefghijklmnop", now=FIXED_NOW
    )

    assert all(task.observed == "[REDACTED]" for task in report.tasks)


def test_models_are_bounded_and_frozen() -> None:
    with pytest.raises(ValueError):
        ReplayTaskResult(task_id="", expected="", observed="", gate="MAYBE", evidence_ref="r")
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="e", observed="o", gate="PASS", evidence_ref="x" * 201
        )
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="x" * 20_001, observed="", gate="PASS", evidence_ref="r"
        )
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="", observed="", gate="PASS", evidence_ref="r", extra=1
        )

    with pytest.raises(ValueError):
        AuditReplayReport(
            report_id="r",
            at=FIXED_NOW,
            owner=OWNER,
            tasks=(
                ReplayTaskResult(
                    task_id="t", expected="", observed="", gate="PASS", evidence_ref="r"
                ),
            )
            * 51,
            gate="PASS",
        )
    result = ReplayTaskResult(task_id="t", expected="", observed="", gate="PASS", evidence_ref="r")
    with pytest.raises(ValueError):
        result.gate = "FAIL"  # type: ignore[misc]


def test_runner_exception_fails_closed() -> None:
    def boom(_task_id: str) -> str:
        raise RuntimeError("runner crashed")

    report = run_audit_replay(_gold_set(), owner=OWNER, runner=boom, now=FIXED_NOW)

    assert report.gate == "FAIL"
    assert all(task.gate == "FAIL" for task in report.tasks)
    assert all(task.evidence_ref == "runner_error" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)
    assert report.drift == ("t1", "t2")


def test_non_string_runner_output_fails_closed() -> None:
    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda _: None,
        now=FIXED_NOW,  # type: ignore[return-value]
    )

    assert report.gate == "FAIL"
    assert all(task.evidence_ref == "runner_error" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)


def test_whitespace_difference_matches_base_grading() -> None:
    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: " e1 " if task_id == "t1" else " e2 ",
        now=FIXED_NOW,
    )

    assert report.gate == "PASS"
    assert all(task.gate == "PASS" for task in report.tasks)


def test_audit_caveats_record_task_id_keyed_replay() -> None:
    report = run_audit_replay(_gold_set(), owner=OWNER, runner=lambda _: "", now=FIXED_NOW)

    assert "task_id_keyed_replay" in report.caveats


def test_oversized_gold_set_rejected() -> None:
    tasks = tuple(GoldTask(task_id=f"t{i}", prompt=f"p{i}", expected="e") for i in range(51))
    gold = GoldSet(set_id="big", owner=OWNER, tasks=tasks)

    with pytest.raises(ValueError, match="bound"):
        run_audit_replay(gold, owner=OWNER, runner=lambda _: "e", now=FIXED_NOW)


def test_oversized_task_id_rejected() -> None:
    gold = GoldSet(
        set_id="long-id",
        owner=OWNER,
        tasks=(GoldTask(task_id="x" * 201, prompt="p", expected="e"),),
    )

    with pytest.raises(ValueError, match="task_id"):
        run_audit_replay(gold, owner=OWNER, runner=lambda _: "e", now=FIXED_NOW)


def test_report_id_is_stable_for_identical_inputs() -> None:
    args = {"owner": OWNER, "runner": lambda _: "", "now": FIXED_NOW}
    first = run_audit_replay(_gold_set(), **args)
    second = run_audit_replay(_gold_set(), **args)
    later = run_audit_replay(
        _gold_set(), owner=OWNER, runner=lambda _: "", now=FIXED_NOW.replace(year=2027)
    )

    assert first.report_id == second.report_id
    assert later.report_id != first.report_id


def test_audit_replay_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/audit_replay.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source
