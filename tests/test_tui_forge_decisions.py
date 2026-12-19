"""T10 decision tests: dispatch guards, approval binding, read-only view.

Disposable fixtures only; no server, model or file is involved. The approval
view must never approve, merge or ship.
"""

from __future__ import annotations

import pytest

from agency.ui.screens.forge_decisions import (
    AUTHORITIES,
    Decision,
    DecisionError,
    Decisions,
    JobState,
)


def _decisions(**overrides) -> Decisions:
    job = JobState(
        job_id="job-1",
        owner="alice",
        candidate="cand-a",
        attempt=2,
        checks={
            1: [("lint", "pass"), ("tests", "fail")],
            2: [("lint", "pass"), ("tests", "")],
        },
    )
    base = Decisions(job=job, now=100.0)
    for name, value in overrides.items():
        setattr(base, name, value)
    return base


def _approval(**overrides) -> Decision:
    values = {
        "authority": "job_approval",
        "approver": "alice",
        "candidate": "cand-a",
        "attempt": 2,
        "expires_at": 200.0,
    }
    values.update(overrides)
    return Decision(**values)


def test_no_implicit_write_and_default_cancel() -> None:
    decisions = _decisions()
    with pytest.raises(DecisionError, match="Cancel"):
        decisions.request_dispatch(
            request_id="d-1", scope="queue-wide", authorized=True, configured=True
        )
    assert decisions.dispatch_log == {}


def test_dispatch_needs_authorization_and_configuration() -> None:
    decisions = _decisions()
    with pytest.raises(DecisionError, match="not authorized"):
        decisions.request_dispatch(
            request_id="d-1", scope="queue-wide", authorized=False, configured=True, confirmed=True
        )
    with pytest.raises(DecisionError, match="configuration"):
        decisions.request_dispatch(
            request_id="d-1", scope="queue-wide", authorized=True, configured=False, confirmed=True
        )


def test_queue_wide_dispatch_is_labelled_explicitly() -> None:
    decisions = _decisions()
    label = decisions.request_dispatch(
        request_id="d-1", scope="queue-wide", authorized=True, configured=True, confirmed=True
    )
    assert "whole queue" in label and "queue-wide" in label


def test_job_specific_dispatch_needs_verified_backend_support() -> None:
    decisions = _decisions()
    with pytest.raises(DecisionError, match="verified job-specific"):
        decisions.request_dispatch(
            request_id="d-1",
            scope="job",
            job_id="job-1",
            authorized=True,
            configured=True,
            confirmed=True,
        )
    decisions.backend_supports_job_actions = True
    label = decisions.request_dispatch(
        request_id="d-1",
        scope="job",
        job_id="job-1",
        authorized=True,
        configured=True,
        confirmed=True,
    )
    assert "job job-1" in label


def test_uncertain_dispatch_blocks_further_actions_until_reconciled() -> None:
    decisions = _decisions()
    decisions.request_dispatch(
        request_id="d-1", scope="queue-wide", authorized=True, configured=True, confirmed=True
    )
    decisions.note_lost_reply("d-1")
    with pytest.raises(DecisionError, match="reconcile dispatch d-1"):
        decisions.request_dispatch(
            request_id="d-2", scope="queue-wide", authorized=True, configured=True, confirmed=True
        )
    with pytest.raises(DecisionError, match="stays unresolved"):
        decisions.reconcile("d-1", job_id=None)  # missing receipt
    assert decisions.reconcile("d-1", job_id="job-1").startswith("Dispatch d-1 reconciled")
    decisions.request_dispatch(
        request_id="d-2", scope="queue-wide", authorized=True, configured=True, confirmed=True
    )


def test_approval_verification_covers_every_refusal() -> None:
    decisions = _decisions(approvals={"job_approval": _approval()})
    ok = decisions.verify_approval("job_approval", owner="alice", candidate="cand-a", attempt=2)
    assert ok == (True, "")
    assert decisions.verify_approval("merge", owner="alice", candidate="cand-a", attempt=2) == (
        False,
        "missing_approval",
    )
    assert decisions.verify_approval(
        "job_approval", owner="mallory", candidate="cand-a", attempt=2
    ) == (False, "wrong_owner")
    decisions.now = 200.0
    assert decisions.verify_approval(
        "job_approval", owner="alice", candidate="cand-a", attempt=2
    ) == (False, "expired_authority")
    decisions.now = 100.0
    assert decisions.verify_approval(
        "job_approval", owner="alice", candidate="cand-b", attempt=2
    ) == (False, "changed_candidate")


def test_a_review_cannot_transfer_to_a_new_attempt() -> None:
    decisions = _decisions(approvals={"job_approval": _approval(attempt=1)})
    assert decisions.verify_approval(
        "job_approval", owner="alice", candidate="cand-a", attempt=2
    ) == (False, "stale_evidence_for_attempt")
    assert decisions.verify_approval(
        "job_approval", owner="alice", candidate="cand-a", attempt=1
    ) == (True, "")


def test_checks_are_shown_per_attempt() -> None:
    decisions = _decisions()
    checks = decisions.checks_by_attempt()
    assert checks[1] == ("lint=pass", "tests=fail")
    assert checks[2] == ("lint=pass", "tests=Not run")


def test_opening_an_approval_never_approves_or_ships(monkeypatch: pytest.MonkeyPatch) -> None:
    import agency.forge.ship as ship_mod
    from agency.forge import remote_merge

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the approval view must never decide")

    monkeypatch.setattr(ship_mod, "ship_branch", boom)
    monkeypatch.setattr(remote_merge, "plan_remote_merge", boom)
    decisions = _decisions(approvals={"job_approval": _approval()})
    view = decisions.open_approval()
    assert view["shipping"] == "terminal shipping is not part of this release"
    assert "job_approval=granted" in view["authorities"]


def test_authorities_stay_distinct() -> None:
    decisions = _decisions(approvals={"job_approval": _approval()})
    view = decisions.open_approval()
    assert "job_approval=granted" in view["authorities"]
    for other in ("draft_acceptance", "code_authority", "merge", "release"):
        assert f"{other}=not granted" in view["authorities"]
    assert set(AUTHORITIES) == {
        "draft_acceptance",
        "code_authority",
        "job_approval",
        "merge",
        "release",
    }
