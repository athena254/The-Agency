"""Bind a passed lattice decision to resource-side enforcement (ADR-005).

A passed :class:`~agency.lattice.governance.DecisionOutcome` and its pinned
policy/affected snapshot are turned into one task-scoped execution grant. That
grant is verified at the point of use (its nonce consumed there), fenced with a
monotonic token and finalised into a durable receipt. A durable intent is
written before the effect: an intent without a receipt is never a success and
is reported as UNCERTAIN, so a crash between effect and receipt fails closed.

All time is caller-supplied committed time; no clock, randomness or network.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Final

from agency.consensus.fencing import FencingStoreError, FinalityReceipt
from agency.consensus.fencing_commit import FencingCommitOutcome, GrantFencingCommit
from agency.consensus.grant_guard import enforce_grant
from agency.consensus.grants import (
    ExecutionGrant,
    GrantError,
    GrantLedger,
    GrantRejection,
    _derive_nonce,
)
from agency.lattice.governance import DecisionOutcome, DecisionPolicy
from agency.lattice.resource_guard import GuardedEffect
from agency.peers.canonical import SchemaError, digest_json
from agency.peers.identities import PeerIdentity, consumer_id_from_ingress
from agency.peers.log import PeerLog

__all__ = [
    "GRANT_LIFETIME_MS",
    "BridgeOutcome",
    "BridgeRefusal",
    "DecisionActuatorBridge",
    "derive_decision_grant",
]

#: Bounded lifetime of a derived task grant, well under the protocol ceiling.
GRANT_LIFETIME_MS: Final = 60_000
_DERIVATION_DOMAIN: Final = "lattice-decision-actuation-v1"
_ZERO_ROOT: Final = "0" * 64


class BridgeRefusal(str, Enum):
    """Closed set of fail-closed bridge outcomes (only ``None`` is success)."""

    MISSING_DECISION = "missing_decision"
    EXPIRED_DECISION = "expired_decision"
    VETOED_DECISION = "vetoed_decision"
    UNKNOWN_GRANT = "unknown_grant"
    GRANT_REJECTED = "grant_rejected"
    REPLAY = "replay"
    FENCING_CONFLICT = "fencing_conflict"
    UNCERTAIN = "uncertain"
    EFFECT_FAILED = "effect_failed"


@dataclass(frozen=True, slots=True)
class BridgeOutcome:
    """What the bridge decided about one effect. ``ok`` is true only on a receipt."""

    ok: bool
    refusal: BridgeRefusal | None
    decision_id: str
    grant_digest: str
    token: int | None = None
    receipt: FinalityReceipt | None = None
    detail: str = ""


def derive_decision_grant(
    ledger: GrantLedger,
    decision: DecisionOutcome,
    policy: DecisionPolicy,
    affected: Mapping[str, str],
    *,
    issuer: PeerIdentity | ExecutionGrant,
    bft_time_ms: int,
) -> ExecutionGrant:
    """Issue a deterministic grant or match a supplied grant to the same terms."""
    seed = digest_json(
        {
            "domain": _DERIVATION_DOMAIN,
            "decision_id": decision.decision_id,
            "policy_version": policy.policy_version,
            "proposal_version": policy.proposal_version,
            "kind": policy.kind,
            "affected": sorted(affected.items()),
        }
    )
    proposal_id = "prop_" + seed[:32]
    task_id = "decision:" + seed
    expires = bft_time_ms + GRANT_LIFETIME_MS
    consumers = tuple(
        sorted(
            consumer_id_from_ingress(ingress="lattice-decision", subject=voter)
            for voter in affected
        )
    )
    if isinstance(issuer, ExecutionGrant):
        if (
            issuer.action is not None
            or issuer.proposal_id != proposal_id
            or issuer.task_id != task_id
            or issuer.issued_at_ms != bft_time_ms
            or issuer.expires_at_ms != expires
            or issuer.affected_consumers != consumers
            or issuer.nonce
            != _derive_nonce(
                issuer_peer_id=issuer.issuer_peer_id,
                proposal_id=proposal_id,
                task_id=task_id,
                issued_at_ms=bft_time_ms,
            )
        ):
            raise GrantError("supplied grant differs from decision terms")
        return issuer
    return ledger.issue(
        issuer,
        proposal_id=proposal_id,
        task_id=task_id,
        issued_at_ms=bft_time_ms,
        expires_at_ms=expires,
        affected_consumers=consumers,
    )


class DecisionActuatorBridge:
    """Enforce one passed decision at the resource boundary, once, fail-closed."""

    def __init__(
        self,
        *,
        ledger: GrantLedger,
        fencer: GrantFencingCommit,
        log: PeerLog,
        issuer: PeerIdentity | ExecutionGrant,
    ) -> None:
        self._ledger = ledger
        self._fencer = fencer
        self._log = log
        self._issuer = issuer

    def execute(
        self,
        decision: DecisionOutcome | None,
        policy: DecisionPolicy,
        affected: Mapping[str, str],
        *,
        bft_time_ms: int,
        resource_id: str,
        executor: Callable[[], str] | GuardedEffect,
        expected_grant_digest: str | None = None,
    ) -> BridgeOutcome:
        """Verify, fence and run the effect once; never claim an unreceipted success."""
        if decision is None or not decision.decision_id:
            return self._refuse(BridgeRefusal.MISSING_DECISION, detail="no decision")
        if decision.status == "expired":
            return self._refuse(
                BridgeRefusal.EXPIRED_DECISION, decision.decision_id, detail="decision expired"
            )
        if decision.status == "denied" or (decision.status == "passed" and not decision.granted):
            return self._refuse(
                BridgeRefusal.VETOED_DECISION,
                decision.decision_id,
                detail="; ".join(decision.reasons) or "decision denied",
            )
        if decision.status != "passed":
            return self._refuse(
                BridgeRefusal.MISSING_DECISION,
                decision.decision_id,
                detail=f"decision is {decision.status}",
            )
        if not affected:
            return self._refuse(
                BridgeRefusal.UNKNOWN_GRANT, decision.decision_id, detail="empty affected snapshot"
            )

        try:
            grant = derive_decision_grant(
                self._ledger,
                decision,
                policy,
                affected,
                issuer=self._issuer,
                bft_time_ms=bft_time_ms,
            )
        except (GrantError, SchemaError, TypeError, ValueError) as exc:
            return self._refuse(BridgeRefusal.UNKNOWN_GRANT, decision.decision_id, detail=str(exc))
        digest = grant.digest
        if expected_grant_digest is not None and expected_grant_digest != digest:
            return self._refuse(
                BridgeRefusal.UNKNOWN_GRANT,
                decision.decision_id,
                digest,
                "grant digest does not match the decision",
            )

        if self._unreceipted_intent(digest):
            return self._refuse(
                BridgeRefusal.UNCERTAIN,
                decision.decision_id,
                digest,
                "intent without durable receipt",
            )

        if isinstance(self._issuer, ExecutionGrant):
            if grant.issuer_peer_id != self._log.peer_id:
                return self._refuse(
                    BridgeRefusal.UNKNOWN_GRANT, decision.decision_id, digest, "wrong grant issuer"
                )
            # Preflight does not consume the nonce. Enforce it again at the effect.
            check = self._ledger.verify(grant, bft_time_ms=bft_time_ms)
            if not check.ok:
                refusal = (
                    BridgeRefusal.REPLAY
                    if check.reason is GrantRejection.REPLAY
                    else BridgeRefusal.GRANT_REJECTED
                )
                return self._refuse(
                    refusal, decision.decision_id, digest, "supplied grant rejected"
                )

        fence = self._fencer.begin(grant_digest=digest, resource_id=resource_id)
        if fence.outcome is FencingCommitOutcome.REPLAYED:
            return BridgeOutcome(
                False,
                BridgeRefusal.REPLAY,
                decision.decision_id,
                digest,
                receipt=fence.receipt,
                detail="already executed",
            )
        if fence.outcome is not FencingCommitOutcome.COMMITTED or fence.token is None:
            return self._refuse(
                BridgeRefusal.FENCING_CONFLICT,
                decision.decision_id,
                digest,
                f"fencing begin: {fence.outcome.value}: {fence.detail or ''}",
            )
        token = fence.token

        self._append(
            "intent",
            {"grant_digest": digest, "resource_id": resource_id, "token": token},
            bft_time_ms=bft_time_ms,
        )
        verification = enforce_grant(grant, ledger=self._ledger, bft_time_ms=bft_time_ms)
        if not verification.ok:
            reason = verification.reason
            self._append(
                "outcome",
                {
                    "grant_digest": digest,
                    "status": "FAILED",
                    "reason": reason.value if reason else "",
                },
                bft_time_ms=bft_time_ms,
            )
            refusal = (
                BridgeRefusal.REPLAY
                if reason is GrantRejection.REPLAY
                else BridgeRefusal.GRANT_REJECTED
            )
            return self._refuse(
                refusal,
                decision.decision_id,
                digest,
                f"grant: {reason.value if reason else 'rejected'}",
            )

        effect_outcome: str
        try:
            effect_outcome = (
                executor.run(grant, self._ledger)
                if isinstance(executor, GuardedEffect)
                else executor()
            )
        except Exception as exc:  # noqa: BLE001 - fail closed, keep the intent as UNCERTAIN
            self._append(
                "outcome",
                {"grant_digest": digest, "status": "FAILED"},
                bft_time_ms=bft_time_ms,
            )
            return self._refuse(
                BridgeRefusal.EFFECT_FAILED,
                decision.decision_id,
                digest,
                f"effect failed: {type(exc).__name__}",
            )

        try:
            receipt = self._fencer.finalize(
                grant_digest=digest,
                resource_id=resource_id,
                token=token,
                outcome=effect_outcome,
            )
        except FencingStoreError as exc:
            return self._refuse(
                BridgeRefusal.FENCING_CONFLICT,
                decision.decision_id,
                digest,
                f"fencing finalize: {exc}",
            )
        self._append(
            "outcome",
            {"grant_digest": digest, "status": "EXECUTED", "receipt_digest": receipt.digest()},
            bft_time_ms=bft_time_ms,
        )
        self._append("executed_grant", {"grant_digest": digest}, bft_time_ms=bft_time_ms)
        return BridgeOutcome(True, None, decision.decision_id, digest, token=token, receipt=receipt)

    def reconcile(self, *, bft_time_ms: int) -> tuple[str, ...]:
        """Durably mark unreceipted intents UNCERTAIN; never turn them into success."""
        records = self._log.records()
        intents = {
            rec.payload["grant_digest"]
            for rec in records
            if rec.kind == "intent" and isinstance(rec.payload.get("grant_digest"), str)
        }
        reconciled = {
            rec.payload["grant_digest"]
            for rec in records
            if rec.kind == "reconciliation" and isinstance(rec.payload.get("grant_digest"), str)
        }
        uncertain = tuple(
            sorted(
                digest
                for digest in intents
                if digest not in reconciled and self._fencer.receipt(digest) is None
            )
        )
        for digest in uncertain:
            self._append(
                "reconciliation",
                {"grant_digest": digest, "status": "UNCERTAIN"},
                bft_time_ms=bft_time_ms,
            )
        return uncertain

    def _unreceipted_intent(self, digest: str) -> bool:
        if self._fencer.receipt(digest) is not None:
            return False
        return any(
            rec.kind == "intent" and rec.payload.get("grant_digest") == digest
            for rec in self._log.records()
        )

    def _append(self, kind: str, payload: dict[str, object], *, bft_time_ms: int) -> None:
        head = self._log.head()
        self._log.append(
            kind,
            payload,
            membership_epoch=head.membership_epoch if head is not None else 0,
            membership_root=head.membership_root if head is not None else _ZERO_ROOT,
            ts=bft_time_ms,
        )

    @staticmethod
    def _refuse(
        refusal: BridgeRefusal,
        decision_id: str = "",
        grant_digest: str = "",
        detail: str = "",
    ) -> BridgeOutcome:
        return BridgeOutcome(False, refusal, decision_id, grant_digest, detail=detail)
