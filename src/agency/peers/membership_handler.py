"""Membership update and revocation record wiring (Tier 3 peer-layer).

Hermetic: no clock/network; all values caller-supplied.
"""

from __future__ import annotations

from typing import Any

from agency.consensus.grants import GrantRevocation, verify_revocation
from agency.peers.authority import PeerAuthority
from agency.peers.canonical import MAX_MEMBERS, digest_json, validate_digest, validate_timestamp
from agency.peers.log import PeerLog
from agency.peers.membership import Membership


def membership_proposal_id(candidate: Membership, reason_digest: str) -> str:
    """The candidate root covers the predecessor, epoch, keys, roles and removals."""
    return (
        "prop_"
        + digest_json(
            {
                "validator_membership_v1": candidate.root,
                "reason": validate_digest(reason_digest),
            }
        )[:32]
    )


def _rotation_evidence(
    authority: PeerAuthority, candidate: Membership, reason: str, ts: int
) -> dict[str, Any]:
    current = authority.membership
    previous = {member.peer_id: member for member in current.members}
    removed = previous.keys() - {member.peer_id for member in candidate.members}
    if (
        current.member_count != MAX_MEMBERS
        or candidate.member_count != MAX_MEMBERS
        or candidate.epoch != current.epoch + 1
        or candidate.prev_epoch_digest != current.root
        or candidate.policy_version != current.policy_version
        or any("validator" not in member.roles for member in current.members)
        or len(candidate.removed) != len(removed)
        or {entry.peer_id for entry in candidate.removed} != removed
        or any(
            entry.removed_epoch != candidate.epoch or entry.reason_digest != reason
            for entry in candidate.removed
        )
    ):
        raise ValueError("invalid validator transition")
    for member in candidate.members:
        if member.peer_id in previous:
            if member != previous[member.peer_id]:
                raise ValueError("changed retained validator")
        elif member.joined_epoch != candidate.epoch or member.roles != ("validator",):
            raise ValueError("invalid incoming validator")

    proposal = membership_proposal_id(candidate, reason)
    wires = authority.ballot_wires(proposal)
    # Reverify the immutable signed bytes against the outgoing roster.
    verifier = PeerAuthority(current)
    for peer in current.members:
        verifier.registry.register_public_key(peer.peer_id, peer.public_key)
    for wire in wires:
        msg = verifier.submit_ballot(wire)
        if (
            msg.payload["proposal_id"] != proposal
            or msg.payload["proposal_version"] != 1
            or msg.payload["affected_role"] != "peer-voter"
            or not msg.envelope["issued_at_ms"] <= ts < msg.envelope["expires_at_ms"]
            or ts >= msg.payload["expires_at_ms"]
        ):
            raise ValueError("invalid membership vote")
    if not verifier.quorum_met(proposal):
        raise ValueError("membership quorum missing")
    return {
        "proposal_id": proposal,
        "membership": candidate.to_payload(),
        "ballots": [wire.decode("utf-8") for wire in wires],
    }


def apply_membership_update(
    authority: PeerAuthority,
    log: PeerLog,
    *,
    new_membership: Membership,
    reason_digest: str,
    epoch: int,
    ts: int,
) -> bool:
    """Apply a signed membership change to authority and append a log record."""
    try:
        validate_digest(reason_digest)
        validate_timestamp(ts)
        head = log.head()
        if (
            head is None
            or head.membership_root != authority.membership.root
            or head.membership_epoch != authority.epoch
            or epoch != new_membership.epoch
        ):
            return False
        changed = new_membership != authority.membership
        evidence = {}
        if changed:
            evidence = _rotation_evidence(authority, new_membership, reason_digest, ts)
            # Public keys alone convey no vote. Eligibility changes only after the log commits.
            for member in new_membership.members:
                authority.registry.register_public_key(member.peer_id, member.public_key)
        log.append(
            "reconciliation",
            {"membership_root": new_membership.root, "reason_digest": reason_digest, **evidence},
            membership_epoch=epoch,
            membership_root=new_membership.root,
            ts=ts,
        )
        if changed:
            authority._install_membership(new_membership)
    except Exception:  # noqa: BLE001
        return False
    return True


def record_revocation(
    log: PeerLog,
    *,
    grant_digest: str,
    revocation: GrantRevocation,
    pinned_issuers: Any,
    epoch: int,
    membership_root: str,
    ts: int,
) -> bool:
    """Verify a revocation and, if valid, append a REVOKED outcome record."""
    if not verify_revocation(revocation, pinned_issuers=pinned_issuers):
        return False
    try:
        log.append(
            "outcome",
            {"grant_digest": grant_digest, "status": "REVOKED"},
            membership_epoch=epoch,
            membership_root=membership_root,
            ts=ts,
        )
    except Exception:  # noqa: BLE001
        return False
    return True
