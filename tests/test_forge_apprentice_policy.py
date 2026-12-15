"""Gap 5: the apprentice is a bounded worker path, not just a label.

Risky classes are refused, tool budgets have a hard cap, promotion needs
recorded evidence, and the policy is rendered into the work order. The
dispatcher-facing helper exposes reasons and caveats for the parent to wire.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.apprentice_policy import (
    DEFAULT_TOOL_BUDGET_CAP,
    PROMOTION_TASK_THRESHOLD,
    ApprenticePolicy,
    PromotionEvidence,
    ToolBudgetMeter,
    can_take,
    enforce_apprentice_policy,
    refusal_reasons,
    render_apprentice_policy,
    tool_budget,
)
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.promotion_ledger import PromotionLedger
from agency.forge.work_order import WorkOrder, render_work_order
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report

_PROMOTED = PromotionEvidence(
    passed_tasks=PROMOTION_TASK_THRESHOLD, isolation_violations=0, approver="human-lead"
)


def test_apprentice_refuses_risky_and_unknown_classes() -> None:
    assert can_take("apprentice", "trivial") is True
    assert can_take("apprentice", "risky") is False
    # Promotion never unlocks risky work for an apprentice.
    assert can_take("apprentice", "risky", promotion_evidence=_PROMOTED) is False
    assert can_take("apprentice", "unknown") is False
    assert "apprentice_refuses_risky_class" in refusal_reasons("apprentice", "risky")


def test_standard_class_admitted_by_apprentice_only_default() -> None:
    # Owner decision: apprentices are the only workers, so standard work is
    # admitted on the internal lane. Narrowed policies still gate it behind
    # promotion evidence.
    assert can_take("apprentice", "standard") is True
    narrowed = ApprenticePolicy(allowed_classes=("trivial",))
    assert can_take("apprentice", "standard", policy=narrowed) is False
    assert (
        can_take("apprentice", "standard", promotion_evidence=PromotionEvidence(), policy=narrowed)
        is False
    )
    assert can_take("apprentice", "standard", promotion_evidence=_PROMOTED, policy=narrowed) is True
    assert "apprentice_requires_promotion_evidence" in refusal_reasons(
        "apprentice", "standard", policy=narrowed
    )


def test_non_apprentice_roles_are_not_constrained() -> None:
    assert can_take("striker", "risky") is True
    assert can_take("blacksmith", "standard") is True


def test_promotion_evidence_is_recorded_and_checked() -> None:
    assert _PROMOTED.is_sufficient() is True
    assert PromotionEvidence(passed_tasks=9, approver="lead").is_sufficient() is False
    assert PromotionEvidence(passed_tasks=10, approver="").is_sufficient() is False
    assert (
        PromotionEvidence(passed_tasks=10, approver="lead", isolation_violations=1).is_sufficient()
        is False
    )
    assert str(PROMOTION_TASK_THRESHOLD) in _PROMOTED.render()
    assert "status=sufficient" in _PROMOTED.render()


def test_tool_budget_is_capped_for_apprentices() -> None:
    assert tool_budget("apprentice", 999) == DEFAULT_TOOL_BUDGET_CAP
    assert tool_budget("apprentice", 3) == 3
    assert tool_budget("striker", 40) == 40
    custom = ApprenticePolicy(tool_budget_cap=5)
    assert tool_budget("apprentice", 999, policy=custom) == 5


def test_tool_budget_meter_refuses_the_call_that_would_exceed_the_limit() -> None:
    meter = ToolBudgetMeter(2)
    assert meter.acquire() is True
    assert meter.acquire() is True
    assert meter.acquire() is False  # call 3 under a 2-cap: refused, not counted
    assert meter.used == 2
    assert meter.limit == 2
    assert ToolBudgetMeter(0).acquire() is False


def test_enforcement_result_exposes_reasons_budget_and_caveats() -> None:
    refused = enforce_apprentice_policy("apprentice", "risky", 99)
    assert refused.allowed is False
    assert "apprentice_refuses_risky_class" in refused.reasons
    assert refused.effective_tool_budget == DEFAULT_TOOL_BUDGET_CAP
    assert "apprentice_policy_evaluated" in refused.caveats
    assert "tool_budget_capped" in refused.caveats

    promoted = enforce_apprentice_policy("apprentice", "standard", 4, promotion_evidence=_PROMOTED)
    assert promoted.allowed is True
    assert promoted.effective_tool_budget == 4
    assert "tool_budget_capped" not in promoted.caveats
    assert "promotion_evidence_recorded" in promoted.caveats
    assert "apprentice_promoted" in promoted.caveats


def test_policy_rendered_into_apprentice_work_order(tmp_path: Path) -> None:
    order = WorkOrder(
        title="Tidy docs",
        task="Fix a typo in the README.",
        repo=str(tmp_path),
        role="apprentice",
        job_class="trivial",
        tool_budget=50,
        promotion_evidence=_PROMOTED,
    )
    text = render_work_order(order)
    assert "APPRENTICE POLICY (enforced)" in text
    assert "ALLOWED" in text
    assert "at most 12 tool calls" in text
    assert "risky classes are always refused" in text
    assert "recorded promotion evidence" in text
    assert "status=sufficient" in text


def test_render_excludes_policy_for_strikers(tmp_path: Path) -> None:
    text = render_work_order(
        WorkOrder(title="Ship", task="Build a thing", repo=str(tmp_path), role="striker")
    )
    assert "APPRENTICE POLICY" not in text
    assert render_apprentice_policy("striker", "risky") == ""


def test_render_marks_refused_class(tmp_path: Path) -> None:
    order = WorkOrder(
        title="Harden auth",
        task="Refuse risky work.",
        repo=str(tmp_path),
        role="apprentice",
        job_class="risky",
    )
    text = render_work_order(order)
    assert "risky -> REFUSED" in text


# --------------------------------------------------------------------------- #
# Phase 3: assignment is validated before any worker starts
# --------------------------------------------------------------------------- #


def test_submit_rejects_unknown_role_before_any_job_exists(tmp_path: Path) -> None:
    ops = BlacksmithOps(str(tmp_path / "jobs.db"))
    try:
        with pytest.raises(ValueError, match="unknown forge role"):
            ops.submit("Bad role", "do work", FAKE_REPO, role="wizard")
        assert ops.status().total == 0
    finally:
        ops.close()


def test_work_order_refuses_unknown_role_without_empty_instructions(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="unknown forge role"):
        WorkOrder(title="Bad", task="do work", repo=str(tmp_path), role="wizard")


def test_unavailable_worker_blocks_before_runner_starts(tmp_path: Path) -> None:
    calls: list[int] = []

    def runner(*_a: object, **_k: object) -> object:
        calls.append(1)
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        worker_available=lambda _job: (False, "no approved connection"),
    )
    try:
        ops.submit("Build", "do work", FAKE_REPO, role="apprentice", job_class="trivial")
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.BLOCKED
        assert "worker_unavailable" in (done.failure_detail or "")
        assert "no approved connection" in (done.failure_detail or "")
        assert calls == []
    finally:
        ops.close()


def test_wrong_runner_and_capability_policy_block_before_launch(tmp_path: Path) -> None:
    external_calls: list[int] = []
    internal_calls: list[dict[str, object]] = []

    def external(*_a: object, **_k: object) -> object:
        external_calls.append(1)
        return _report()

    def internal(*_a: object, **_k: object) -> object:
        internal_calls.append(dict(_k))
        return _report()

    # Striker asked explicitly: runs on the external lane only.
    asked = BlacksmithOps(str(tmp_path / "asked.db"), runner=external, runner_kind="external")
    try:
        asked.submit("Build", "do work", FAKE_REPO, role="striker")
        done = asked.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert len(external_calls) == 1
    finally:
        asked.close()

    # Striker on the internal runner kind: refused before any launch.
    wrong = BlacksmithOps(str(tmp_path / "wrong.db"), runner=external, runner_kind="internal")
    try:
        wrong.submit("Build", "do work", FAKE_REPO, role="striker")
        done = wrong.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "wrong_runner" in (done.failure_detail or "")
        assert len(external_calls) == 1  # unchanged
    finally:
        wrong.close()

    refused = BlacksmithOps(str(tmp_path / "refused.db"), runner=internal, runner_kind="internal")
    try:
        refused.submit("Build", "do work", FAKE_REPO, role="apprentice", job_class="risky")
        done = refused.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "apprentice_policy_refused" in (done.failure_detail or "")
        assert internal_calls == []
    finally:
        refused.close()


def test_role_swap_after_claim_is_refused_before_launch(tmp_path: Path) -> None:
    calls: list[int] = []

    def runner(*_a: object, **_k: object) -> object:
        calls.append(1)
        return _report()

    ops = BlacksmithOps(str(tmp_path / "jobs.db"), runner=runner)
    try:
        ops.submit("Build", "do work", FAKE_REPO, role="striker")
        original = ops._claim_job

        def claim_then_swap(candidate: object) -> object:
            claimed = original(candidate)
            if claimed is not None:
                swapped = claimed.model_copy(update={"role": "apprentice"})
                with ops._transaction() as conn:
                    conn.execute(
                        "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
                        (swapped.model_dump_json(), claimed.job_id),
                    )
            return claimed

        ops._claim_job = claim_then_swap  # type: ignore[method-assign]
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "role_swap" in (done.failure_detail or "")
        assert calls == []
    finally:
        ops.close()


def test_unpromoted_gated_apprentice_blocked_before_runner_promoted_runs(
    tmp_path: Path,
) -> None:
    calls: list[int] = []

    def runner(*_a: object, **_k: object) -> object:
        calls.append(1)
        return _report()

    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        promotion_ledger=ledger,
        apprentice_identity="apprentice-1",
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
            promotion_evidence=_PROMOTED,
        )
        blocked = ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "promotion_ledger_refused" in (blocked.failure_detail or "")
        assert calls == []

        # Standard/code is the A2 edit lane; A1/evidence alone never admits it.
        ledger.record_promotion("apprentice-1", approver="human-lead", rung="A2")
        ops.submit(
            "Build again",
            "do work",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="code",
            contract_sha256="a" * 64,
            promotion_evidence=_PROMOTED,
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert len(calls) == 1
    finally:
        ops.close()


def test_docs_apprentice_work_is_not_gated_on_promotion_ledger(tmp_path: Path) -> None:
    calls: list[int] = []

    def runner(*_a: object, **_k: object) -> object:
        calls.append(1)
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        promotion_ledger=PromotionLedger(tmp_path / "promotions.jsonl"),
        apprentice_identity="apprentice-1",
    )
    try:
        ops.submit(
            "Tidy docs",
            "fix a typo",
            FAKE_REPO,
            role="apprentice",
            job_class="standard",
            scope="docs",
            promotion_evidence=_PROMOTED,
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert len(calls) == 1
    finally:
        ops.close()
