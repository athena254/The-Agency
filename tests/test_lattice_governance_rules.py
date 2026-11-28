"""ADR-005 combined decision rule: focused tests for the governance engine."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agency.lattice.governance import (
    DEFAULT_APPROVE_THRESHOLD,
    DEFAULT_POLICY_VERSION,
    GovernanceEngine,
    SignedBallot,
    evaluate_decision,
)
from agency.lattice.models import utc_now
from agency.lattice.reputation import ReputationEngine
from tests.test_lattice.test_governance import FakeLatticeBackend


@pytest.fixture
def engine() -> GovernanceEngine:
    backend = FakeLatticeBackend()
    return GovernanceEngine(backend, ReputationEngine(backend))  # type: ignore[arg-type]


def _ballot(
    decision_id: str,
    voter: str,
    decision: str,
    *,
    seq: int = 1,
    key: str | None = None,
    policy_version: str = DEFAULT_POLICY_VERSION,
    proposal_version: int = 1,
    signature: str | None = None,
    evidence: tuple[str, ...] = (),
) -> SignedBallot:
    return SignedBallot(
        voter_id=voter,
        proposal_id=decision_id,
        policy_version=policy_version,
        proposal_version=proposal_version,
        decision=decision,
        sequence=seq,
        idempotency_key=key or f"{voter}:{seq}",
        signature=signature if signature is not None else f"sig:{voter}:{seq}",
        evidence=evidence,
    )


# -- policy snapshot ----------------------------------------------------- #


async def test_policy_version_and_default_threshold_are_recorded(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler", kind="general", affected={"a": "consumer", "b": "consumer", "c": "consumer"}
    )
    snap = await engine.get_decision_snapshot(pid)
    assert snap["policy"].policy_version == DEFAULT_POLICY_VERSION
    assert snap["policy"].proposal_version == 1
    assert snap["policy"].approve_threshold == DEFAULT_APPROVE_THRESHOLD == 0.66
    assert snap["policy"].kind == "general"
    assert snap["affected"] == {"a": "consumer", "b": "consumer", "c": "consumer"}
    assert (await engine.get_proposal_status(pid)).status == "open"


async def test_owner_must_be_in_affected_snapshot(engine: GovernanceEngine) -> None:
    with pytest.raises(ValueError, match="owner"):
        await engine.open_decision(
            "butler",
            kind="memory_access",
            affected={"a": "consumer"},
            owner_id="outsider",
        )


# -- general decisions ---------------------------------------------------- #


async def test_general_majority_and_threshold_pass(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler", kind="general", affected={"a": "r", "b": "r", "c": "r"}
    )
    for voter in ("a", "b"):
        await engine.cast_ballot(pid, _ballot(pid, voter, "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "c", "approve"))
    assert result["status"] == "passed"
    assert result["outcome"].granted is True


async def test_general_deny_is_evidence_not_veto(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler", kind="general", affected={"a": "r", "b": "r", "c": "r"}
    )
    await engine.cast_ballot(pid, _ballot(pid, "a", "approve"))
    await engine.cast_ballot(pid, _ballot(pid, "b", "deny", evidence=("cost",)))
    result = await engine.cast_ballot(pid, _ballot(pid, "c", "approve"))
    assert result["status"] == "passed"
    assert result["outcome"].deny_count == 1


async def test_general_majority_without_threshold_is_denied(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler",
        kind="general",
        affected={v: "r" for v in ("a", "b", "c", "d", "e")},
        approve_threshold=0.8,
    )
    for voter in ("a", "b", "c"):
        await engine.cast_ballot(pid, _ballot(pid, voter, "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "d", "deny"))
    assert result["status"] == "open"  # e has not voted yet
    result = await engine.cast_ballot(pid, _ballot(pid, "e", "deny"))
    assert result["status"] == "denied"
    assert result["outcome"].granted is False


async def test_missing_input_blocks_until_deadline_then_fails_closed(
    engine: GovernanceEngine,
) -> None:
    pid = await engine.open_decision(
        "butler",
        kind="general",
        affected={v: "r" for v in ("a", "b", "c", "d")},
        deadline=utc_now() + timedelta(hours=1),
    )
    for voter in ("a", "b", "c"):
        await engine.cast_ballot(pid, _ballot(pid, voter, "approve"))
    outcome = await engine.get_decision_outcome(pid)
    assert outcome.status == "open"
    assert outcome.missing_voters == ("d",)
    assert await engine.resolve_decision(pid) == "open"

    expired_id = await engine.open_decision(
        "butler",
        kind="general",
        affected={v: "r" for v in ("a", "b", "c", "d")},
        deadline=utc_now() - timedelta(seconds=1),
    )
    await engine.cast_ballot(expired_id, _ballot(expired_id, "a", "approve"))
    assert await engine.resolve_decision(expired_id) == "expired"
    assert (await engine.get_decision_outcome(expired_id)).granted is False


# -- memory-access decisions --------------------------------------------- #


async def test_memory_owner_deny_vetoes_disclosure(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler",
        kind="memory_access",
        affected={"owner": "owner", "c1": "consumer", "c2": "consumer"},
        owner_id="owner",
        consumers=["c1", "c2"],
    )
    await engine.cast_ballot(pid, _ballot(pid, "owner", "deny", evidence=("secret",)))
    await engine.cast_ballot(pid, _ballot(pid, "c1", "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "c2", "approve"))
    assert result["status"] == "denied"
    assert "owner deny veto" in result["outcome"].reasons


async def test_memory_consumer_deny_vetoes_disclosure(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler",
        kind="memory_access",
        affected={"owner": "owner", "c1": "consumer", "c2": "consumer"},
        owner_id="owner",
        consumers=["c1", "c2"],
    )
    await engine.cast_ballot(pid, _ballot(pid, "owner", "approve"))
    await engine.cast_ballot(pid, _ballot(pid, "c1", "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "c2", "deny", evidence=("opted out",)))
    assert result["status"] == "denied"
    assert "consumer deny veto" in result["outcome"].reasons


async def test_memory_all_approve_grants(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler",
        kind="memory_access",
        affected={"owner": "owner", "c1": "consumer"},
        owner_id="owner",
        consumers=["c1"],
    )
    await engine.cast_ballot(pid, _ballot(pid, "owner", "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "c1", "approve"))
    assert result["status"] == "passed"
    assert result["outcome"].granted is True


# -- ballot integrity ---------------------------------------------------- #


async def test_ballot_rejects_wrong_policy_and_proposal_version(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    with pytest.raises(ValueError, match="policy_version"):
        await engine.cast_ballot(pid, _ballot(pid, "a", "approve", policy_version="peer-policy/2"))
    with pytest.raises(ValueError, match="proposal_version"):
        await engine.cast_ballot(pid, _ballot(pid, "a", "approve", proposal_version=2))


async def test_ballot_requires_signature_and_is_verifiable() -> None:
    backend = FakeLatticeBackend()
    good = GovernanceEngine(
        backend,  # type: ignore[arg-type]
        ReputationEngine(backend),  # type: ignore[arg-type]
        ballot_verifier=lambda b: b.signature.startswith("good:"),
    )
    pid = await good.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    with pytest.raises(ValueError, match="signature"):
        await good.cast_ballot(pid, _ballot(pid, "a", "approve", signature=""))
    with pytest.raises(ValueError, match="signature"):
        await good.cast_ballot(pid, _ballot(pid, "a", "approve", signature="bad:a:1"))
    await good.cast_ballot(pid, _ballot(pid, "a", "approve", signature="good:a:1"))


async def test_ballot_sequence_must_be_monotonic(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    await engine.cast_ballot(pid, _ballot(pid, "a", "approve", seq=2))
    with pytest.raises(ValueError, match="sequence"):
        await engine.cast_ballot(pid, _ballot(pid, "a", "approve", seq=1))
    with pytest.raises(ValueError, match="sequence"):
        await engine.cast_ballot(pid, _ballot(pid, "a", "deny", seq=2, key="a:2b"))


async def test_idempotency_key_replay_is_noop(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    first = await engine.cast_ballot(pid, _ballot(pid, "a", "approve", key="a:1"))
    replay = await engine.cast_ballot(pid, _ballot(pid, "a", "approve", key="a:1"))
    assert replay == first
    assert len((await engine.get_decision_snapshot(pid))["ballots"]) == 1
    with pytest.raises(ValueError, match="idempotency"):
        await engine.cast_ballot(pid, _ballot(pid, "a", "deny", key="a:1", seq=3))


async def test_unaffected_voter_ballot_rejected(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    with pytest.raises(ValueError, match="affected"):
        await engine.cast_ballot(pid, _ballot(pid, "stranger", "approve"))


# -- no override, determinism -------------------------------------------- #


async def test_user_ballot_cannot_override_affected_peers(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision(
        "butler", kind="general", affected={"user": "human", "a": "r", "b": "r", "c": "r"}
    )
    result = await engine.cast_ballot(pid, _ballot(pid, "user", "approve"))
    assert result["status"] == "open"
    await engine.cast_ballot(pid, _ballot(pid, "a", "approve"))
    result = await engine.cast_ballot(pid, _ballot(pid, "b", "approve"))
    assert result["status"] == "open"  # c has not voted: missing input still blocks
    result = await engine.cast_ballot(pid, _ballot(pid, "c", "deny"))
    assert result["status"] == "passed"  # 3/4 approve, deny is evidence, not a veto


async def test_resolution_is_deterministic_from_recorded_evidence(engine: GovernanceEngine) -> None:
    pid = await engine.open_decision("butler", kind="general", affected={"a": "r", "b": "r"})
    await engine.cast_ballot(pid, _ballot(pid, "a", "approve", evidence=["e1"]))
    await engine.cast_ballot(pid, _ballot(pid, "b", "deny"))
    snap = await engine.get_decision_snapshot(pid)
    now = utc_now()
    first = evaluate_decision(
        snap["policy"],
        snap["affected"],
        snap["ballots"],
        snap["deadline"],
        now=now,
        decision_id=pid,
    )
    # Reputation changes after the ballots cannot alter the recorded outcome.
    await engine.reputation.record_task_completion("a", True)
    second = await engine.get_decision_outcome(pid)
    assert first == second
    assert first == evaluate_decision(
        snap["policy"],
        snap["affected"],
        snap["ballots"],
        snap["deadline"],
        now=now,
        decision_id=pid,
    )
