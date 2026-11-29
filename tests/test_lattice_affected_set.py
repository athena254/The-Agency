"""ADR-005: directed relationship graph and immutable affected-set snapshots."""

from __future__ import annotations

import inspect

import pytest

from agency.lattice.api import Lattice, RelationshipGraph
from agency.lattice.models import (
    AffectedSetSnapshot,
    LatticeConfig,
    Relationship,
    RelationshipKind,
)
from agency.memory.service.scope import PrincipalScope
from agency.peers.identities import consumer_id_from_ingress, derive_peer_id_from_raw

RESOURCE = "mem-1"
PRINCIPAL = PrincipalScope(owner_id="owner-1", transport="local", subject_id="subject-1")
PEER_A = derive_peer_id_from_raw(bytes([1]) * 32)
PEER_B = derive_peer_id_from_raw(bytes([2]) * 32)
PEER_C = derive_peer_id_from_raw(bytes([3]) * 32)
CONSUMER = consumer_id_from_ingress(ingress="telegram", subject="chat-1")


def _identities(snapshot: AffectedSetSnapshot) -> set[str]:
    return {member.identity for member in snapshot.members}


def _reasons(snapshot: AffectedSetSnapshot) -> dict[str, str]:
    return {member.identity: member.reason for member in snapshot.members}


def test_relationship_records_derived_identity_reason_and_version() -> None:
    graph = RelationshipGraph()
    owner = graph.record(RESOURCE, PRINCIPAL, RelationshipKind.OWNER, "owns memory")
    assert isinstance(owner, Relationship)
    assert owner.source == RESOURCE
    assert owner.target == PRINCIPAL.agent_id
    assert owner.kind is RelationshipKind.OWNER
    assert owner.reason == "owns memory"
    assert owner.version == 1

    consumer = graph.record(RESOURCE, CONSUMER, "consumer", "reads reports")
    assert consumer.target == CONSUMER
    assert consumer.kind is RelationshipKind.CONSUMER
    assert graph.edges(RESOURCE) == (owner, consumer)


@pytest.mark.parametrize("bad", ["butler", "user", "agent-1", "", "peer_deadbeef", 123, None])
def test_owner_rejects_caller_supplied_identity(bad: object) -> None:
    graph = RelationshipGraph()
    with pytest.raises(ValueError):
        graph.record(RESOURCE, bad, "owner", "claimed ownership")  # type: ignore[arg-type]


def test_owner_cannot_be_a_human_consumer() -> None:
    graph = RelationshipGraph()
    with pytest.raises(ValueError, match="owner"):
        graph.record(RESOURCE, CONSUMER, "owner", "claimed ownership")


def test_affected_snapshot_is_immutable_with_one_reason_per_member() -> None:
    graph = RelationshipGraph()
    graph.record(RESOURCE, PRINCIPAL, "owner", "owns memory")
    graph.record(RESOURCE, PEER_A, "consumer", "needs read access")
    graph.record(RESOURCE, PEER_A, "owner", "co-owns memory")

    snapshot = graph.snapshot_for(RESOURCE, "prop-1")
    assert isinstance(snapshot, AffectedSetSnapshot)
    assert snapshot.proposal_id == "prop-1"
    assert snapshot.version == 1
    assert _identities(snapshot) == {PRINCIPAL.agent_id, PEER_A}
    reasons = _reasons(snapshot)
    assert reasons[PRINCIPAL.agent_id] == "owns memory"
    assert "needs read access" in reasons[PEER_A]
    assert "co-owns memory" in reasons[PEER_A]
    assert isinstance(snapshot.members, tuple)
    with pytest.raises(AttributeError):
        snapshot.members = ()  # type: ignore[misc]
    with pytest.raises(AttributeError):
        snapshot.version = 9  # type: ignore[misc]
    assert graph.snapshot("prop-1") is snapshot


def test_snapshot_version_increments_only_on_change() -> None:
    graph = RelationshipGraph()
    graph.record(RESOURCE, PRINCIPAL, "owner", "owns memory")
    first = graph.snapshot_for(RESOURCE, "prop-1")
    assert graph.snapshot_for(RESOURCE, "prop-1") is first

    other_proposal = graph.snapshot_for(RESOURCE, "prop-2")
    assert other_proposal.version == first.version
    assert other_proposal.proposal_id == "prop-2"

    graph.record(RESOURCE, PEER_B, "consumer", "new consumer")
    second = graph.snapshot_for(RESOURCE, "prop-1")
    assert second.version == first.version + 1
    assert PEER_A not in _identities(first) and PEER_B in _identities(second)

    graph.record(RESOURCE, PEER_B, "consumer", "new consumer")
    assert graph.snapshot_for(RESOURCE, "prop-1") is second

    graph.record(RESOURCE, PEER_B, "consumer", "changed reason")
    third = graph.snapshot_for(RESOURCE, "prop-1")
    assert third.version == second.version + 1

    assert graph.remove(RESOURCE, PEER_B, "consumer") is True
    fourth = graph.snapshot_for(RESOURCE, "prop-1")
    assert fourth.version == third.version + 1
    assert PEER_B not in _identities(fourth)
    assert graph.remove(RESOURCE, PEER_B, "consumer") is False
    assert graph.snapshot_for(RESOURCE, "prop-1") is fourth


def test_snapshot_for_unknown_resource_fails_closed() -> None:
    graph = RelationshipGraph()
    with pytest.raises(ValueError, match="relationship"):
        graph.snapshot_for(RESOURCE, "prop-1")


def test_silent_voter_substitution_rejected() -> None:
    graph = RelationshipGraph()
    graph.record(RESOURCE, PRINCIPAL, "owner", "owns memory")
    graph.record(RESOURCE, PEER_A, "consumer", "read access")
    graph.record(RESOURCE, PEER_B, "consumer", "read access")
    first = graph.snapshot_for(RESOURCE, "prop-1")

    assert graph.validate_voter("prop-1", PEER_B, first.version).reason == "read access"
    with pytest.raises(ValueError, match="affected"):
        graph.validate_voter("prop-1", PEER_C, first.version)
    with pytest.raises(ValueError, match="version"):
        graph.validate_voter("prop-1", PEER_B, first.version + 1)
    with pytest.raises(ValueError, match="snapshot"):
        graph.validate_voter("prop-9", PEER_A, first.version)

    graph.remove(RESOURCE, PEER_B, "consumer")
    graph.record(RESOURCE, PEER_C, "consumer", "replaces former consumer")
    second = graph.snapshot_for(RESOURCE, "prop-1")
    assert second.version == first.version + 1
    assert first.digest != second.digest
    assert PEER_B in _identities(first) and PEER_B not in _identities(second)
    with pytest.raises(ValueError, match="version"):
        graph.validate_voter("prop-1", PEER_C, first.version)
    assert (
        graph.validate_voter("prop-1", PEER_C, second.version).reason == "replaces former consumer"
    )
    with pytest.raises(ValueError, match="affected"):
        graph.validate_voter("prop-1", PEER_B, second.version)


@pytest.mark.parametrize(
    ("source", "target", "kind", "reason"),
    [
        (RESOURCE, PEER_A, "reads", "read access"),
        (RESOURCE, PEER_A, "consumer", ""),
        (RESOURCE, PEER_A, "consumer", "bad\nreason"),
        (RESOURCE, PEER_A, "consumer", 123),
        ("", PEER_A, "consumer", "read access"),
        (RESOURCE, "consumer_deadbeef", "consumer", "read access"),
    ],
)
def test_malformed_relationship_input_fails_closed(
    source: str, target: str, kind: str, reason: object
) -> None:
    graph = RelationshipGraph()
    with pytest.raises(ValueError):
        graph.record(source, target, kind, reason)  # type: ignore[arg-type]


def test_lattice_exposes_graph_without_new_public_coroutine() -> None:
    lattice = Lattice(LatticeConfig(sqlite_path=":memory:"))
    assert isinstance(lattice.relationships, RelationshipGraph)
    assert "relationships" not in {
        name for name, method in inspect.getmembers(Lattice, inspect.iscoroutinefunction)
    }
    edge = lattice.relationships.record(RESOURCE, PRINCIPAL, "owner", "owns memory")
    snapshot = lattice.relationships.snapshot_for(RESOURCE, "prop-1")
    assert edge.target in _identities(snapshot)
