"""Strict-TDD tests for Phase 2b bounded review loop (review_loop.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from agency.forge.review_loop import RepairContext, run_bounded_review_loop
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


def _failing(round_no: int, *, message: str = "boom") -> ReviewReport:
    finding = ReviewFinding(rule_id=f"R{round_no}", severity="high", message=message)
    return _report(score=2, gate="FAIL", findings=(finding,), unresolved_high=1)


class _Store:
    """Minimal injected attempt store (a dict satisfies the Protocol)."""

    def __init__(self) -> None:
        self.data: dict[str, int] = {}

    def load(self, task_id: str) -> int:
        return self.data.get(task_id, 0)

    def save(self, task_id: str, attempts: int) -> None:
        self.data[task_id] = attempts


def test_repair_loop_fail_then_pass_uses_at_most_three_attempts() -> None:
    repairs: list[RepairContext] = []
    reviews = (_failing(1), _report(score=5))

    result = run_bounded_review_loop(
        "task-r1", lambda round_no: reviews[round_no - 1], repair=repairs.append
    )

    assert len(repairs) == 1  # one initial attempt + one repair
    assert repairs[0].attempt == 2
    assert result.attempts == 2
    assert result.gate == "PASS"
    assert result.stopped_reason == "pass"


def test_identical_failure_twice_stops_early() -> None:
    repairs: list[RepairContext] = []

    result = run_bounded_review_loop("task-r2", lambda round_no: _failing(1), repair=repairs.append)

    assert len(repairs) == 1  # no third worker call
    assert result.stopped_reason == "identical_failure"
    assert result.gate == "FAIL"


def test_three_distinct_failures_stop_at_the_attempt_cap() -> None:
    repairs: list[RepairContext] = []

    result = run_bounded_review_loop(
        "task-r3", lambda round_no: _failing(round_no), repair=repairs.append
    )

    assert len(repairs) == 2  # the bound: initial attempt + two repairs
    assert result.attempts == 3
    assert result.stopped_reason == "attempt_cap"
    assert result.gate == "FAIL"


def test_unchanged_diff_stops_early() -> None:
    repairs: list[RepairContext] = []
    diffs = iter(["diff-1", "diff-1", "diff-1"])

    result = run_bounded_review_loop(
        "task-r4",
        lambda round_no: _failing(round_no),
        repair=repairs.append,
        diff_identity=lambda: next(diffs),
    )

    assert len(repairs) == 1
    assert result.stopped_reason == "unchanged_diff"


def test_attempt_cap_survives_a_restart() -> None:
    store = _Store()
    repairs: list[RepairContext] = []

    first = run_bounded_review_loop(
        "task-r5", lambda round_no: _failing(1), repair=repairs.append, attempt_store=store
    )
    assert first.stopped_reason == "identical_failure"
    assert store.load("task-r5") == 2

    second = run_bounded_review_loop(
        "task-r5", lambda round_no: _failing(round_no), repair=repairs.append, attempt_store=store
    )

    assert len(repairs) == 2  # never more than two repairs across the restart
    assert second.attempts == 3
    assert second.stopped_reason == "attempt_cap"
    assert store.load("task-r5") == 3


def test_repair_context_is_sanitized_and_public() -> None:
    repairs: list[RepairContext] = []
    secret = "sk-abcdefghijklmnop1234"

    run_bounded_review_loop(
        "task-r6",
        lambda round_no: _failing(1, message=f"hardcoded secret {secret}"),
        repair=repairs.append,
        allowed_files=("src/items.py", "tests/test_items.py"),
        public_reproduction="python -m pytest tests/test_items.py",
    )

    context = repairs[0]
    assert secret not in context.failure
    assert "R1" in context.failure
    assert context.allowed_files == ("src/items.py", "tests/test_items.py")
    assert context.public_reproduction == "python -m pytest tests/test_items.py"


def test_max_attempts_is_validated() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        run_bounded_review_loop("task-r7", lambda _: _report(), max_attempts=0)


def test_review_loop_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/review_loop.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


# --------------------------------------------------------------------------- #
# X14: five-point review policy
# --------------------------------------------------------------------------- #
def test_five_point_policy_requires_a_real_five() -> None:
    from agency.forge.review_loop import five_point_verdict

    perfect = run_bounded_review_loop("t", lambda _round: _report(score=5))
    verdict = five_point_verdict(perfect)
    assert verdict.passed is True
    assert verdict.score == 5

    four = run_bounded_review_loop("t", lambda _round: _report(score=4))
    assert four.gate == "PASS"  # the loop's own threshold is 4
    below = five_point_verdict(four)
    assert below.passed is False
    assert below.score == 4  # the actual score, never rounded up

    finding = ReviewFinding(rule_id="R1", severity="medium", message="m")
    with_finding = run_bounded_review_loop(
        "t", lambda _round: _report(score=5, findings=(finding,))
    )
    assert with_finding.gate == "PASS"  # a medium finding still passes the loop
    flagged = five_point_verdict(with_finding)
    assert flagged.passed is False
    assert flagged.actionable_findings == 1
    assert flagged.reason.startswith("actionable_findings")


def test_five_point_policy_at_the_cap_reports_the_actual_score() -> None:
    from agency.forge.review_loop import five_point_verdict

    capped = run_bounded_review_loop(
        "t", lambda _round: _report(score=3, gate="FAIL"), max_rounds=2
    )

    verdict = five_point_verdict(capped)

    assert capped.stopped_reason == "round_cap"
    assert verdict.passed is False
    assert verdict.score == 3
    assert verdict.reason == "loop_not_passed:round_cap"
