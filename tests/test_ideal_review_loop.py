"""Strict-TDD tests for Phase 2b bounded review loop (review_loop.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from agency.forge.review_loop import run_bounded_review_loop
from agency.forge.reviewer import ReviewFinding, ReviewReport


def _report(
    *,
    score: int = 5,
    gate: Literal["PASS", "FAIL"] = "PASS",
    findings: tuple[ReviewFinding, ...] = (),
    unresolved_high: int = 0,
) -> ReviewReport:
    """Build a real ReviewReport with only the gate-relevant fields varied."""
    return ReviewReport(
        report_id="fixed-report-id",
        created_at=datetime.now(UTC),
        root="/repo",
        gate=gate,
        score=score,
        threshold=4,
        rounds=1,
        max_rounds=5,
        findings=findings,
        unresolved_high=unresolved_high,
    )


def test_first_passing_round_uses_real_score() -> None:
    seen: list[int] = []

    def fake_review(round_no: int) -> ReviewReport:
        seen.append(round_no)
        return _report(score=5)

    result = run_bounded_review_loop("task-1", fake_review)

    assert seen == [1]
    assert result.score == 5
    assert result.gate == "PASS"
    assert result.stopped_reason == "pass"
    assert len(result.rounds) == 1
    assert result.rounds[0].round == 1
    assert result.rounds[0].score == 5
    assert result.rounds[0].gate == "PASS"
    assert result.rounds[0].unresolved_high == 0
    assert result.rounds[0].finding_ids == ()


def test_multiple_rounds_then_pass() -> None:
    reports = (_report(score=2, gate="FAIL"), _report(score=4, gate="PASS"))
    seen: list[int] = []

    def fake_review(round_no: int) -> ReviewReport:
        seen.append(round_no)
        return reports[round_no - 1]

    result = run_bounded_review_loop("task-2", fake_review)

    assert seen == [1, 2]
    assert result.score == 4
    assert result.gate == "PASS"
    assert result.stopped_reason == "pass"
    assert [r.round for r in result.rounds] == [1, 2]
    assert [r.score for r in result.rounds] == [2, 4]


def test_fail_at_cap_reports_last_real_score() -> None:
    seen: list[int] = []

    def fake_review(round_no: int) -> ReviewReport:
        seen.append(round_no)
        return _report(score=1, gate="FAIL")

    result = run_bounded_review_loop("task-3", fake_review, max_rounds=3)

    assert seen == [1, 2, 3]
    assert result.stopped_reason == "round_cap"
    assert result.gate == "FAIL"
    assert result.score == 1
    assert [r.score for r in result.rounds] == [1, 1, 1]
    assert [r.round for r in result.rounds] == [1, 2, 3]


def test_timeout_stops_before_next_review_call() -> None:
    times = iter([0.0, 10.0, 20.0])
    seen: list[int] = []

    def fake_clock() -> float:
        return next(times)

    def fake_review(round_no: int) -> ReviewReport:
        seen.append(round_no)
        return _report(score=1, gate="FAIL")

    result = run_bounded_review_loop(
        "task-4", fake_review, max_rounds=5, deadline_s=5.0, clock=fake_clock
    )

    assert seen == [1]
    assert result.stopped_reason == "timeout"
    assert result.gate == "FAIL"
    assert result.score == 1
    assert [r.round for r in result.rounds] == [1]


def test_reviewer_error_yields_no_invented_score() -> None:
    def fake_review(round_no: int) -> ReviewReport:
        raise RuntimeError("reviewer exploded")

    result = run_bounded_review_loop("task-5", fake_review)

    assert result.stopped_reason == "reviewer_error"
    assert result.score is None
    assert result.gate == "FAIL"
    assert result.rounds == ()
    assert "not_a_human_approval" in result.caveats
    assert "does_not_authorize_merge_or_deploy" in result.caveats


def test_max_rounds_above_hard_cap_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_rounds"):
        run_bounded_review_loop("task-6", lambda _: _report(), max_rounds=6)


def test_unresolved_high_finding_keeps_the_loop_going() -> None:
    finding = ReviewFinding(rule_id="high-risk", severity="high", message="fix me")
    seen: list[int] = []

    def fake_review(round_no: int) -> ReviewReport:
        seen.append(round_no)
        if round_no == 1:
            return _report(findings=(finding,), unresolved_high=1)
        return _report()

    result = run_bounded_review_loop("task-7", fake_review)
    assert seen == [1, 2]
    assert result.gate == "PASS"
    assert result.stopped_reason == "pass"


def test_review_loop_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/review_loop.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source
