"""A passed lattice decision binds to one fenced, receipted resource effect (ADR-005).

Hermetic: real Ed25519 grants, the real fencing store and a real PeerLog WAL,
no clock/network/keys. A crash window (intent without a receipt) is reconciled
as UNCERTAIN and never reported as success.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus.fencing import FencingStateStore
from agency.consensus.fencing_commit import GrantFencingCommit
from agency.consensus.grant_guard import enforce_grant
from agency.consensus.grants import GrantLedger
from agency.lattice.actuator_bridge import (
    BridgeRefusal,
    DecisionActuatorBridge,
    derive_decision_grant,
)
from agency.lattice.governance import DecisionOutcome, DecisionPolicy
from agency.peers.canonical import digest_json
from agency.peers.identities import PeerIdentity, consumer_id_from_ingress
from agency.peers.log import PeerLog
from agency.peers.membership import derive_genesis_membership

POLICY_VERSION = "lattice-policy/1"
BFT = 1000
RESOURCE = "resource_alpha"
DECISION_ID = "prop_" + "a" * 32


def _decision(
    status: str = "passed",
    granted: bool = True,
    reasons: tuple[str, ...] = ("majority and approve threshold met",),
) -> DecisionOutcome:
    return DecisionOutcome(
        status=status,
        granted=granted,
        approve_count=2,
        deny_count=0,
        abstain_count=0,
        affected_count=2,
        missing_voters=(),
        reasons=reasons,
        decision_id=DECISION_ID,
    )


def _policy(kind: str = "general") -> DecisionPolicy:
    return DecisionPolicy(
        policy_version=POLICY_VERSION,
        proposal_version=1,
        approve_threshold=0.66,
        kind=kind,
    )


def _affected() -> dict[str, str]:
    return {
        consumer_id_from_ingress(ingress="telegram", subject="alice"): "owner",
        consumer_id_from_ingress(ingress="telegram", subject="bob"): "consumer",
    }


def _setup(tmp_path: Path) -> dict[str, Any]:
    ids = [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(4)]
    members = [
        {
            "peer_id": identity.peer_id,
            "public_key": identity.fingerprint,
            "roles": ["validator"],
            "joined_epoch": 1,
        }
        for identity in ids
    ]
    membership = derive_genesis_membership(members, policy_version=POLICY_VERSION)
    ledger = GrantLedger(membership=membership)
    store = FencingStateStore(db_path=tmp_path / "fencing.db")
    fencer = GrantFencingCommit(store=store, ledger=ledger)
    log = PeerLog(
        tmp_path / "peer.log",
        peer_id=ids[0].peer_id,
        genesis={
            "epoch": membership.epoch,
            "membership_root": membership.root,
            "policy_version": membership.policy_version,
        },
        expected_genesis_root=membership.root,
    )
    log.open()
    bridge = DecisionActuatorBridge(ledger=ledger, fencer=fencer, log=log, issuer=ids[0])
    return {
        "ids": ids,
        "membership": membership,
        "ledger": ledger,
        "store": store,
        "fencer": fencer,
        "log": log,
        "bridge": bridge,
        "affected": _affected(),
    }


def _record_effect(effects: list[str]) -> str:
    effects.append("done")
    return "completed"


def _run(
    ctx: dict[str, Any],
    decision: DecisionOutcome | None,
    executor: Any,
    *,
    bft: int = BFT,
    expected: str | None = None,
) -> Any:
    return ctx["bridge"].execute(
        decision,
        _policy(),
        ctx["affected"],
        bft_time_ms=bft,
        resource_id=RESOURCE,
        executor=executor,
        expected_grant_digest=expected,
    )


# -- happy path ---------------------------------------------------------- #


def test_passed_decision_executes_with_durable_receipt(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    effects: list[str] = []

    def effect() -> str:
        effects.append("done")
        return "completed"

    result = _run(ctx, _decision(), effect)
    assert result.ok is True
    assert result.refusal is None
    assert effects == ["done"]
    assert result.token == 1
    assert result.receipt is not None
    assert result.receipt.grant_digest == result.grant_digest
    assert result.receipt.resource_id == RESOURCE
    assert result.receipt.fencing_token == 1
    assert result.receipt.outcome == "completed"
    assert len(ctx["fencer"].receipts) == 1
    assert [rec.kind for rec in ctx["log"].records()] == [
        "genesis",
        "intent",
        "outcome",
        "executed_grant",
    ]

    # The receipt and the durable intent both survive a reopen.
    receipt_digest = result.receipt.digest()
    ctx["store"].close()
    ctx["log"].close()
    with FencingStateStore(db_path=tmp_path / "fencing.db") as reopened:
        stored = reopened.receipt(result.grant_digest)
        assert stored is not None
        assert stored.digest() == receipt_digest
    reopened_log = PeerLog(
        tmp_path / "peer.log",
        peer_id=ctx["ids"][0].peer_id,
        genesis={
            "epoch": ctx["membership"].epoch,
            "membership_root": ctx["membership"].root,
            "policy_version": POLICY_VERSION,
        },
        expected_genesis_root=ctx["membership"].root,
    )
    reopened_log.open()
    assert reopened_log.verify().ok is True
    assert any(rec.kind == "executed_grant" for rec in reopened_log.records())
    reopened_log.close()


# -- fail closed on the decision ----------------------------------------- #


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        (None, BridgeRefusal.MISSING_DECISION),
        (
            _decision("open", False, ("missing affected input",)),
            BridgeRefusal.MISSING_DECISION,
        ),
        (_decision("expired", False, ("deadline exceeded",)), BridgeRefusal.EXPIRED_DECISION),
        (_decision("denied", False, ("owner deny veto",)), BridgeRefusal.VETOED_DECISION),
    ],
)
def test_non_passed_decisions_refuse(
    tmp_path: Path, decision: DecisionOutcome | None, expected: BridgeRefusal
) -> None:
    ctx = _setup(tmp_path)
    effects: list[str] = []
    result = _run(ctx, decision, lambda: _record_effect(effects))
    assert result.ok is False
    assert result.refusal is expected
    assert effects == []
    assert ctx["fencer"].receipts == ()
    assert not any(rec.kind == "intent" for rec in ctx["log"].records())


# -- fail closed on the grant -------------------------------------------- #


def test_unknown_grant_digest_refuses(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    effects: list[str] = []
    result = _run(ctx, _decision(), lambda: _record_effect(effects), expected="f" * 64)
    assert result.ok is False
    assert result.refusal is BridgeRefusal.UNKNOWN_GRANT
    assert effects == []
    assert ctx["fencer"].receipts == ()


def test_consumed_nonce_refuses_as_replay(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    decision, policy, affected = _decision(), _policy(), ctx["affected"]
    grant = derive_decision_grant(
        ctx["ledger"], decision, policy, affected, issuer=ctx["ids"][0], bft_time_ms=BFT
    )
    enforce_grant(grant, ledger=ctx["ledger"], bft_time_ms=BFT)
    effects: list[str] = []
    result = _run(ctx, decision, lambda: _record_effect(effects))
    assert result.ok is False
    assert result.refusal is BridgeRefusal.REPLAY
    assert effects == []
    assert ctx["fencer"].receipts == ()


def test_revoked_grant_refuses_fencing_conflict(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    decision, policy, affected = _decision(), _policy(), ctx["affected"]
    grant = derive_decision_grant(
        ctx["ledger"], decision, policy, affected, issuer=ctx["ids"][0], bft_time_ms=BFT
    )
    ctx["ledger"].revoke(ctx["ids"][1], grant, reason_digest=digest_json({"reason": "superseded"}))
    effects: list[str] = []
    result = _run(ctx, decision, lambda: _record_effect(effects))
    assert result.ok is False
    assert result.refusal is BridgeRefusal.FENCING_CONFLICT
    assert "revoked" in result.detail
    assert effects == []
    assert ctx["fencer"].receipts == ()


def test_replay_of_executed_decision_refuses_without_reexecuting(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    effects: list[str] = []

    def effect() -> str:
        effects.append("done")
        return "completed"

    first = _run(ctx, _decision(), effect)
    assert first.ok is True
    second = _run(ctx, _decision(), effect)
    assert second.ok is False
    assert second.refusal is BridgeRefusal.REPLAY
    assert second.receipt == first.receipt
    assert effects == ["done"]
    assert len(ctx["fencer"].receipts) == 1


# -- fail closed on the effect / crash reconciliation -------------------- #


def test_effect_failure_never_claims_success(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)

    def effect() -> str:
        raise RuntimeError("boom")

    result = _run(ctx, _decision(), effect)
    assert result.ok is False
    assert result.refusal is BridgeRefusal.EFFECT_FAILED
    assert ctx["fencer"].receipts == ()
    records = ctx["log"].records()
    assert any(rec.kind == "intent" for rec in records)
    assert not any(rec.kind == "executed_grant" for rec in records)


def test_crash_between_effect_and_receipt_reconciles_uncertain(tmp_path: Path) -> None:
    ctx = _setup(tmp_path)
    effects: list[str] = []

    class CrashAfterEffect(Exception):
        pass

    def crash() -> str:
        effects.append("applied")
        raise CrashAfterEffect()

    first = _run(ctx, _decision(), crash)
    assert first.refusal is BridgeRefusal.EFFECT_FAILED
    assert effects == ["applied"]
    assert ctx["fencer"].receipts == ()

    uncertain = ctx["bridge"].reconcile(bft_time_ms=BFT + 1)
    assert uncertain == (first.grant_digest,)
    assert any(
        rec.kind == "reconciliation" and rec.payload.get("status") == "UNCERTAIN"
        for rec in ctx["log"].records()
    )
    assert ctx["bridge"].reconcile(bft_time_ms=BFT + 2) == ()

    def again() -> str:
        effects.append("again")
        return "completed"

    second = _run(ctx, _decision(), again)
    assert second.ok is False
    assert second.refusal is BridgeRefusal.UNCERTAIN
    assert effects == ["applied"]  # never re-executed the crashed effect
    assert ctx["fencer"].receipts == ()  # never claimed success


@pytest.mark.parametrize(
    "change", ["version", "input", "action", "expired", "revoked", "skip", "ok"]
)
def test_skill_at_fenced_resource(tmp_path: Path, change: str) -> None:
    from dataclasses import replace

    from agency.lab.mission_decision import TEXT, count_digest, count_skill
    from agency.lattice.resource_guard import GuardedEffect, ResourceGuard
    from agency.skills.executor import OperationRegistry, SkillExecutor

    ctx = _setup(tmp_path)
    grant = derive_decision_grant(
        ctx["ledger"],
        _decision(),
        _policy(),
        ctx["affected"],
        issuer=ctx["ids"][0],
        bft_time_ms=BFT,
    )
    calls: list[dict[str, Any]] = []
    ops = OperationRegistry()
    ops.register("count", calls.append)
    saved: list[ResourceGuard] = []
    spec = count_skill()
    payload = {"skill": spec.to_dict(), "inputs": {"text": TEXT}}

    def run(guard: ResourceGuard) -> str:
        saved.append(guard)
        if change == "skip":
            return "skipped"
        if change == "action":
            guard("skill.publish", payload)
        if change == "revoked":
            ctx["ledger"].revoke(
                ctx["ids"][1], grant, reason_digest=digest_json({"reason": "stop"})
            )
        executor = SkillExecutor(ops, frozenset(spec.permissions), resource_guard=guard)
        chosen = replace(spec, version="2.0.0") if change == "version" else spec
        result = executor.run(chosen, {"text": "changed" if change == "input" else TEXT})
        assert result.success
        with pytest.raises(PermissionError):
            executor.run(chosen, {"text": TEXT})
        return "completed"

    now = grant.expires_at_ms if change == "expired" else BFT
    try:
        result = _run(ctx, _decision(), GuardedEffect(count_digest(), lambda: now, run))
        assert result.ok == (change == "ok")
        assert calls == ([{"text": TEXT}] if change == "ok" else [])
        assert len(ctx["fencer"].receipts) == int(change == "ok")
        with pytest.raises(PermissionError):
            saved[0]("skill.execute", payload)
    finally:
        ctx["store"].close()
        ctx["log"].close()


@pytest.mark.parametrize("action", ["factory.create", "factory.activate"])
def test_activation_requires_its_own_fenced_grant(tmp_path: Path, action: str) -> None:
    from agency.factory.service import AgentFactory, BlueprintStatus
    from agency.kernel.identity import IdentitySource, Role
    from agency.lattice.resource_guard import GuardedEffect, ResourceGuard, resource_digest

    path = str(tmp_path / "blueprints.db")
    key = ("analyst", "1.0.0")
    setup = AgentFactory(path, authorizer=lambda *_: True)
    try:
        setup.create(
            *key,
            name="Analyst",
            domain="research",
            role=Role.DOMAIN,
            owner_id="owner-a",
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            creator="creator",
        )
        payload = setup.approve(*key, approver="lead", evidence="review").to_dict()
        del payload["created_at"], payload["updated_at"]
    finally:
        setup.close()

    def activate(guard: ResourceGuard) -> str:
        factory = AgentFactory(path, resource_guard=guard)
        try:
            return factory.activate(*key).id
        finally:
            factory.close()

    ctx = _setup(tmp_path)
    try:
        effect = GuardedEffect(resource_digest(action, payload), lambda: BFT, activate)
        result = _run(ctx, _decision(), effect)
        assert result.ok == (action == "factory.activate"), result.detail
        check = AgentFactory(path)
        try:
            expected = BlueprintStatus.ACTIVE if result.ok else BlueprintStatus.APPROVED
            assert check.get(*key).status == expected
        finally:
            check.close()
    finally:
        ctx["store"].close()
        ctx["log"].close()


def test_preissued_grant_executes_once_without_local_issuance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _setup(tmp_path)
    ledger = ctx["ledger"]
    grant = derive_decision_grant(
        ledger, _decision(), _policy(), ctx["affected"], issuer=ctx["ids"][0], bft_time_ms=BFT
    )
    monkeypatch.setattr(ledger, "issue", lambda *a, **kw: pytest.fail("unexpected signing"))
    ctx["bridge"] = DecisionActuatorBridge(
        ledger=ledger, fencer=ctx["fencer"], log=ctx["log"], issuer=grant
    )
    effects: list[str] = []
    result = _run(ctx, _decision(), lambda: _record_effect(effects))
    assert result.ok and result.grant_digest == grant.digest
    assert _run(ctx, _decision(), lambda: _record_effect(effects)).refusal is BridgeRefusal.REPLAY
    assert effects == ["done"]


@pytest.mark.parametrize(
    "fault", ["issuer", "decision", "affected", "time", "signature", "revoked", "nonce"]
)
def test_preissued_grant_rejected_before_fencing(tmp_path: Path, fault: str) -> None:
    ctx = _setup(tmp_path)
    ledger = ctx["ledger"]
    issuer = ctx["ids"][1 if fault == "issuer" else 0]
    grant = derive_decision_grant(
        ledger, _decision(), _policy(), ctx["affected"], issuer=issuer, bft_time_ms=BFT
    )
    decision = _decision()
    if fault == "decision":
        decision = replace(decision, decision_id="prop_" + "b" * 32)
    elif fault == "affected":
        ctx["affected"] = dict.fromkeys(ctx["affected"], "consumer")
    elif fault == "signature":
        grant = replace(grant, signature=bytes(64))
    elif fault == "revoked":
        ledger.revoke(issuer, grant, reason_digest="a" * 64)
    elif fault == "nonce":
        grant = ledger.issue(
            issuer,
            proposal_id=grant.proposal_id,
            task_id=grant.task_id,
            issued_at_ms=BFT,
            expires_at_ms=grant.expires_at_ms,
            affected_consumers=grant.affected_consumers,
            nonce="b" * 32,
        )
    ctx["bridge"] = DecisionActuatorBridge(
        ledger=ledger, fencer=ctx["fencer"], log=ctx["log"], issuer=grant
    )
    result = _run(
        ctx, decision, lambda: pytest.fail("unexpected effect"), bft=BFT + int(fault == "time")
    )
    assert result.refusal in {BridgeRefusal.GRANT_REJECTED, BridgeRefusal.UNKNOWN_GRANT}
    assert not ctx["store"].intents
    assert [r.kind for r in ctx["log"].records()] == ["genesis"]
