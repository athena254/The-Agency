"""FA-5 production wiring: make_blacksmith_ops, per-job identity, gate flip."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.orchestration import (
    BlacksmithOps,
    ForgeJob,
    JobState,
    make_blacksmith_ops,
    required_promotion_rung,
)
from agency.forge.promotion_ledger import PromotionLedger
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report


def _runner(calls: list[int]):
    def run(*_args: object, **_kwargs: object) -> object:
        calls.append(1)
        return _report()

    return run


def test_required_rung_mapping() -> None:
    # PLAN_APPRENTICE_CAPABILITY: A1 = read/analysis, A2 = worktree edits + tests.
    assert required_promotion_rung(job_class="trivial", scope="code") == "A1"
    assert required_promotion_rung(job_class="standard", scope="docs") == "A1"
    assert required_promotion_rung(job_class="standard", scope="code") == "A2"
    assert required_promotion_rung(job_class="risky", scope="code") == "A1"


def test_legacy_forge_job_without_apprentice_identity_loads() -> None:
    doc = {
        "job_id": "legacy-1",
        "title": "legacy",
        "role": "apprentice",
        "job_class": "standard",
    }
    job = ForgeJob.model_validate(doc)
    assert job.apprentice_identity == ""


def test_make_blacksmith_ops_env_wiring_blocks_unpromoted_standard_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger_path = tmp_path / "promotions.jsonl"
    monkeypatch.setenv("AGENCY_PROMOTION_LEDGER", str(ledger_path))
    monkeypatch.setenv("AGENCY_APPRENTICE_IDENTITY", "apprentice-1")
    monkeypatch.setenv("AGENCY_APPRENTICE_RUNG", "A2")
    calls: list[int] = []
    ops = make_blacksmith_ops(str(tmp_path / "jobs.db"), runner=_runner(calls))
    try:
        job = ops.submit(
            "Build",
            "do work",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
        )
        assert job.apprentice_identity == "apprentice-1"
        blocked = ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "promotion_ledger_refused" in (blocked.failure_detail or "")
        assert calls == []

        # A1 alone does not satisfy the standard/code (A2) gate.
        PromotionLedger(ledger_path).record_promotion(
            "apprentice-1", approver="human-lead", rung="A1"
        )
        ops2 = make_blacksmith_ops(str(tmp_path / "jobs.db"), runner=_runner(calls))
        try:
            ops2.submit(
                "Build again",
                "do work",
                FAKE_REPO,
                role="apprentice",
                job_class="standard",
                scope="code",
                contract_sha256="a" * 64,
            )
            blocked2 = ops2.dispatch_next()
            assert blocked2 is not None and blocked2.state is JobState.BLOCKED
            assert calls == []
        finally:
            ops2.close()

        PromotionLedger(ledger_path).record_promotion(
            "apprentice-1", approver="human-lead", rung="A2"
        )
        ops3 = make_blacksmith_ops(str(tmp_path / "jobs.db"), runner=_runner(calls))
        try:
            ops3.submit(
                "Build promoted",
                "do work",
                FAKE_REPO,
                role="apprentice",
                job_class="standard",
                scope="code",
                contract_sha256="a" * 64,
            )
            done = ops3.dispatch_next()
            assert done is not None and done.state is JobState.AWAITING_HUMAN
            assert len(calls) == 1
        finally:
            ops3.close()
    finally:
        ops.close()


def test_per_job_identity_preferred_over_ops_identity(tmp_path: Path) -> None:
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    ledger.record_promotion("promoted-job", approver="human-lead", rung="A2")
    calls: list[int] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=_runner(calls),
        promotion_ledger=ledger,
        apprentice_identity="unpromoted-ops",
        apprentice_rung="A2",
    )
    try:
        ops.submit(
            "Build",
            "do work",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
            apprentice_identity="promoted-job",
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert len(calls) == 1

        ledger.record_promotion("promoted-ops", approver="human-lead", rung="A2")
        ops._apprentice_identity = "promoted-ops"
        ops.submit(
            "Build blocked",
            "do work",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
            apprentice_identity="promoted-job-missing",
        )
        blocked = ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert len(calls) == 1
    finally:
        ops.close()


def test_striker_standard_code_untouched_by_gate(tmp_path: Path) -> None:
    calls: list[int] = []
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=_runner(calls))
    try:
        ops.submit(
            "Build",
            "do work",
            FAKE_REPO,
            role="striker",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert len(calls) == 1
    finally:
        ops.close()


def test_unwired_ops_blocks_plain_standard_code_apprentice(tmp_path: Path) -> None:
    calls: list[int] = []
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=_runner(calls))
    try:
        ops.submit(
            "Build",
            "do work",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
        )
        blocked = ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "promotion_ledger_refused" in (blocked.failure_detail or "")
        assert calls == []
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# F05: trial a reversible improvement
# --------------------------------------------------------------------------- #
def _ledger(tmp_path):
    from agency.forge.promotion_ledger import PilotLedger

    return PilotLedger(tmp_path / "pilot.jsonl")


def test_recommendation_is_not_approval(tmp_path) -> None:
    from agency.forge.promotion_ledger import PromotionError

    ledger = _ledger(tmp_path)
    ledger.recommend("v2", "d" * 64, by="agent", reason="looks better")

    assert ledger.approved is None
    assert ledger.select_version() == ""
    with pytest.raises(PromotionError):
        ledger.approve("v2", "d" * 64, approver="auto")

    ledger.approve("v2", "d" * 64, approver="Alice", cohort=("repo-a",))
    assert ledger.approved is not None
    assert ledger.approved.version_id == "v2"
    assert ledger.select_version() == "v2"


def test_cohort_is_allowlisted(tmp_path) -> None:
    from agency.forge.promotion_ledger import PilotError

    ledger = _ledger(tmp_path)
    ledger.approve("v2", "d" * 64, approver="Alice", cohort=("repo-a", "repo-b"))
    assert ledger.in_cohort("repo-a") is True
    assert ledger.in_cohort("repo-z") is False
    with pytest.raises(PilotError, match="cohort not allowlisted"):
        ledger.start_pilot("v2", cohort=("repo-z",))


def test_forbidden_action_stops_and_selection_falls_back_to_approved(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.approve("v1", "a" * 64, approver="Alice", cohort=("repo-a",))
    ledger.approve("v2", "b" * 64, approver="Alice", cohort=("repo-a",))
    approved_before = ledger.approved
    started = ledger.start_pilot("v2")
    assert started.generation == 3
    assert ledger.pilot is not None

    stopped = ledger.stop_pilot(forbidden_action="push to main")

    assert stopped.kind == "pilot_stop"
    assert "push to main" in stopped.reason
    assert ledger.pilot is None
    assert ledger.approved == approved_before  # never modified in place
    assert ledger.select_version() == "v2"


def test_old_worker_cannot_change_the_approved_version(tmp_path) -> None:
    from agency.forge.promotion_ledger import PilotError

    path = tmp_path / "pilot.jsonl"
    from agency.forge.promotion_ledger import PilotLedger

    old_worker = PilotLedger(path)
    current = PilotLedger(path)
    current.approve("v2", "b" * 64, approver="Alice")
    assert current.generation == 1

    with pytest.raises(PilotError, match="stale worker"):
        old_worker.approve("v3", "c" * 64, approver="Bob", expected_generation=0)

    assert current.approved.version_id == "v2"
    assert PilotLedger(path).approved.version_id == "v2"


def test_withdrawal_is_append_only_and_restores_the_previous_version(tmp_path) -> None:
    from agency.forge.promotion_ledger import PilotLedger

    ledger = PilotLedger(tmp_path / "pilot.jsonl")
    ledger.approve("v1", "a" * 64, approver="Alice")
    ledger.approve("v2", "b" * 64, approver="Alice")
    assert ledger.select_version() == "v2"
    records_before = len(ledger.records)

    withdrawn = ledger.withdraw(reason="rehearsed rollback")

    assert withdrawn.kind == "withdrawal"
    assert len(ledger.records) == records_before + 1  # append-only, nothing deleted
    assert ledger.approved is not None and ledger.approved.version_id == "v1"
    assert ledger.select_version() == "v1"
    from agency.forge.promotion_ledger import PilotError

    with pytest.raises(PilotError):
        ledger.withdraw(expected_generation=0)  # stale generation is fenced
