"""Guard the bounded review retry delay and the failure classification."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agency.forge import orchestration, reviewer
from agency.forge.orchestration import JobState, classify_failure
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _ops, _report

FIXED = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Every row runs on a fake clock (the transition timestamp is pinned)."""
    monkeypatch.setattr(orchestration, "_now", lambda: FIXED.isoformat())
    return FIXED


def test_review_retry_delay_is_bounded() -> None:
    # A 60 s sleep on each of two retries cost ~120 s of pure waiting on a
    # flaky review. Keep the delay small; keep the retry count unchanged.
    assert reviewer.REVIEW_RETRY_DELAY_S <= 5.0
    assert reviewer.REVIEW_MAX_PROVIDER_RETRIES == 2


@pytest.mark.parametrize(
    ("failure", "expected_action", "expected_state"),
    [
        ("worker command not found: opencode", "setup", JobState.BLOCKED),
        ("assignment policy refused risky work", "stop", JobState.BLOCKED),
        ("worker timeout; outcome unknown", "uncertain", JobState.UNCERTAIN),
        ("AssertionError: expected 5 == 4", "repair", JobState.FAILED),
        ("ECONNREFUSED provider endpoint", "retry", JobState.FAILED),
    ],
)
def test_classifier_decides_before_retry(
    tmp_path, clock, failure: str, expected_action: str, expected_state: JobState
) -> None:
    assert classify_failure(failure_detail=failure) == expected_action
    calls: list[int] = []

    def runner(*_a, **_k):
        calls.append(1)
        return _report("FAIL", failure=failure)

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit("t", "task", FAKE_REPO, role="striker")
        first = ops.dispatch_next()
        assert first is not None and first.state is JobState.FAILED

        second = ops.dispatch_next()
        assert second is not None
        assert second.state is expected_state
        # The fake clock stamped the transition.
        assert second.updated_at == FIXED.isoformat()
        if expected_state is JobState.FAILED:
            assert second.attempts == 2
            assert len(calls) == 2
        else:
            assert second.attempts == 1
            assert len(calls) == 1, "a non-retryable class must not call the worker again"
    finally:
        ops.close()


def test_transient_retry_is_bounded_then_blocks(tmp_path, clock) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report("FAIL", failure="ECONNREFUSED provider"))
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker")
        states = []
        for _ in range(3):
            done = ops.dispatch_next()
            assert done is not None
            states.append(done.state)
        assert states == [JobState.FAILED, JobState.FAILED, JobState.BLOCKED]
        assert ops.get(job.job_id).attempts == 3
    finally:
        ops.close()


def test_stop_action_never_retries(tmp_path, clock) -> None:
    calls: list[int] = []

    def runner(*_a, **_k):
        calls.append(1)
        return _report("FAIL", failure="policy denied: protected path")

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit("t", "task", FAKE_REPO, role="striker")
        assert ops.dispatch_next().state is JobState.FAILED
        stopped = ops.dispatch_next()
        assert stopped is not None and stopped.state is JobState.BLOCKED
        assert len(calls) == 1
        assert ops.dispatch_next() is None
    finally:
        ops.close()


def test_uncertain_job_is_never_claimed_or_blindly_resurrected(tmp_path, clock) -> None:
    def runner(*_a, **_k):
        raise RuntimeError("worker exploded mid-write")

    ops, _ = _ops(tmp_path, runner)
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker")
        failed = ops.dispatch_next()
        assert failed is not None and failed.state is JobState.FAILED
        unknown = ops.dispatch_next()
        assert unknown is not None and unknown.state is JobState.UNCERTAIN
        assert ops.dispatch_next() is None, "an unknown external effect is never re-run"

        assert ops.resurrect_blocked() == ()
        assert ops.get(job.job_id).state is JobState.UNCERTAIN

        revived = ops.resurrect_blocked(human_approved=True)
        assert revived and revived[0].state is JobState.QUEUED
    finally:
        ops.close()
