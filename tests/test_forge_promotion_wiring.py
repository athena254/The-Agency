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
