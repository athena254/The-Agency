"""FA-5 per-rung promotion ledger and A2 helper tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agency.forge.apprentice_policy import PROMOTION_TASK_THRESHOLD, PromotionEvidence
from agency.forge.assignment_policy import (
    RUNNER_INTERNAL,
    validate_forge_assignment,
)
from agency.forge.promotion_ledger import PromotionError, PromotionLedger
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report

_PROMOTED_EVIDENCE = PromotionEvidence(
    passed_tasks=PROMOTION_TASK_THRESHOLD, isolation_violations=0, approver="human-lead"
)


def test_old_format_jsonl_loads_as_a1(tmp_path: Path) -> None:
    path = tmp_path / "promotions.jsonl"
    path.write_text(
        json.dumps(
            {
                "apprentice": "apprentice-1",
                "approver": "human-lead",
                "at": "2026-01-01T00:00:00+00:00",
                "note": "legacy",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ledger = PromotionLedger(path)
    assert ledger.is_promoted("apprentice-1") is True
    assert ledger.is_promoted("apprentice-1", "A1") is True
    assert ledger.is_promoted("apprentice-1", "A2") is False
    assert ledger.highest_rung("apprentice-1") == "A1"


def test_a1_and_a2_are_distinct_pairs_and_duplicate_a2_refused(tmp_path: Path) -> None:
    path = tmp_path / "promotions.jsonl"
    ledger = PromotionLedger(path)
    a1 = ledger.record_promotion("apprentice-1", approver="human-lead")
    assert a1.rung == "A1"
    assert a1.blueprint == ""
    a2 = ledger.record_promotion(
        "apprentice-1", approver="human-lead", rung="A2", blueprint="apprentice@2.0.0"
    )
    assert a2.rung == "A2"
    assert a2.blueprint == "apprentice@2.0.0"
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice-1", approver="human-lead", rung="A2")
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice-1", approver="human-lead", rung="A1")
    reopened = PromotionLedger(path)
    assert reopened.is_promoted("apprentice-1", "A2") is True
    assert reopened.highest_rung("apprentice-1") == "A2"


def test_higher_rung_satisfies_lower_and_invalid_rung_refused(tmp_path: Path) -> None:
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    assert ledger.highest_rung("nobody") is None
    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A3")
    assert ledger.is_promoted("apprentice-1", "A1") is True
    assert ledger.is_promoted("apprentice-1", "A2") is True
    assert ledger.is_promoted("apprentice-1", "a3") is True
    assert ledger.is_promoted("apprentice-1", "A9") is False
    with pytest.raises(PromotionError):
        ledger.record_promotion("apprentice-2", approver="human-lead", rung="A9")


def test_a1_only_refused_at_a2_assignment_gate(tmp_path: Path) -> None:
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A1")
    gated = {
        "role": "apprentice",
        "runner_kind": RUNNER_INTERNAL,
        "job_class": "standard",
        "promotion_required": True,
        "promotion_ledger": ledger,
        "apprentice_identity": "apprentice-1",
    }
    at_a1 = validate_forge_assignment(promotion_rung="A1", **gated)
    assert at_a1.admitted is True
    at_a2 = validate_forge_assignment(promotion_rung="A2", **gated)
    assert at_a2.admitted is False
    assert at_a2.code == "promotion_ledger_refused"
    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A2")
    assert validate_forge_assignment(promotion_rung="A2", **gated).admitted is True


def test_promotion_evidence_counts_as_a1_equivalent_only() -> None:
    base = {
        "role": "apprentice",
        "runner_kind": RUNNER_INTERNAL,
        "job_class": "standard",
        "promotion_required": True,
        "promotion_evidence": _PROMOTED_EVIDENCE,
    }
    assert validate_forge_assignment(promotion_rung="A1", **base).admitted is True
    refused = validate_forge_assignment(promotion_rung="A2", **base)
    assert refused.admitted is False
    assert refused.code == "promotion_ledger_refused"


def test_a2_edit_helper_refuses_a1_only_and_delegates_when_a2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.forge import apprentice as apprentice_module

    seen: list[object] = []

    def fake_edit(*args: object, **kwargs: object) -> object:
        seen.append(1)
        return _report()

    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", fake_edit)
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A1")
    refused = apprentice_module.run_apprentice_edit_a2(
        FAKE_REPO,
        [],
        "edit",
        promotion_ledger=ledger,
        apprentice_identity="apprentice-1",
    )
    assert refused.gate == "FAIL"
    assert "A2" in refused.failure_detail
    assert seen == []

    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A2")
    admitted = apprentice_module.run_apprentice_edit_a2(
        FAKE_REPO,
        [],
        "edit",
        promotion_ledger=ledger,
        apprentice_identity="apprentice-1",
    )
    assert admitted.gate == "PASS"
    assert seen == [1]


def test_factory_promote_apprentice_a2_grants_edit_and_test_ceilings(tmp_path: Path) -> None:
    from agency.agents.registry import AgentRegistry as RuntimeRegistry
    from agency.factory.apprentice import (
        A2_CAPABILITIES,
        A2_CEILINGS,
        promote_apprentice_a2,
    )
    from agency.factory.prompts import PromptRegistry
    from agency.factory.prompts_builtin import ensure_builtin_prompts
    from agency.factory.service import AgentFactory, BlueprintStatus
    from agency.kernel.policies import ActionClass
    from agency.kernel.registry import AgentRegistry as KernelRegistry

    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    ensure_builtin_prompts(prompts)
    kernels = KernelRegistry()
    factory = AgentFactory(
        str(tmp_path / "factory.db"),
        authorizer=lambda actor, perm: perm == "agent.approve" and actor == "lead",
        allowed_capabilities=set(A2_CAPABILITIES) | {"inspect"},
        kernel_registry=kernels,
        runtime_registry=RuntimeRegistry(),
        is_prompt_published=prompts.is_published,
        prompt_resolver=prompts,
    )
    try:
        factory.create("apprentice", "1.0.0", "Apprentice", capabilities=["forge"], creator="owner")
        factory.approve("apprentice", "1.0.0", approver="lead", evidence="base review")
        factory.activate("apprentice", "1.0.0")
        agent_id = promote_apprentice_a2(
            factory, "apprentice", approver="lead", evidence="A2 promotion"
        )
        latest = factory.list_versions("apprentice")[-1]
        assert latest.status is BlueprintStatus.ACTIVE
        assert latest.capabilities == A2_CAPABILITIES
        assert latest.capability_ceilings == A2_CEILINGS
        agent = kernels.get_required(agent_id)
        assert agent.capability_level("forge.edit") is ActionClass.L2_CONTROLLED_TESTING
        assert agent.capability_level("forge.test") is ActionClass.L2_CONTROLLED_TESTING
        assert agent.capability_level("forge.read") is ActionClass.L1_SAFE_ANALYSIS
    finally:
        factory.close()
        prompts.close()
