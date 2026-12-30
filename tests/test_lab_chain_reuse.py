"""Exercise consecutive missions with real signed ballots and in-memory block replay."""

from pathlib import Path
from time import time_ns
from unittest.mock import Mock

import pytest

from agency.lab.comet_agency_net import AgencyNetRunner, agency_members, replay_chain
from agency.lab.mission import prepare
from agency.lab.mission_comet import commit_mission, verify_committed_mission
from agency.peer_envelope import decode_envelope
from agency.peers.identities import PeerIdentity
from agency.peers.membership import derive_genesis_membership


@pytest.mark.parametrize("base", [-3, 1, True])
def test_invalid_sequence_base(tmp_path: Path, base: int) -> None:
    with pytest.raises(ValueError, match="sequence_base"):
        prepare(tmp_path, sequence_base=base)
    assert not list(tmp_path.iterdir())


def test_two_missions_share_chain_but_not_proofs(tmp_path: Path) -> None:
    runner = Mock(spec=AgencyNetRunner)
    runner.identities = [PeerIdentity.generate() for _ in range(4)]
    runner.pinned_membership = derive_genesis_membership(
        agency_members(runner.identities), policy_version="peer-policy/1"
    )
    participants = [PeerIdentity.generate() for _ in range(4)]
    blocks: list[tuple[int, str, int, list[bytes]]] = []

    def broadcast(index: int, wire: bytes) -> tuple[str, int]:
        height = len(blocks) + 1
        blocks.append((height, "shared", time_ns() // 1_000_000, [wire]))
        return str(height), 0

    runner.broadcast_tx.side_effect = broadcast
    runner.commit_height.side_effect = lambda index, tx, label: int(tx)
    runner.app_hash_oracle.side_effect = lambda phase, index, height: replay_chain(
        runner.pinned_membership, blocks[:height]
    )[1]

    proofs = []
    for base in (0, 3):
        root = tmp_path / str(base)
        pins = prepare(
            root, validators=runner.identities, participants=participants, sequence_base=base
        )
        proofs.append((pins, commit_mission(runner, root, pins)))

    sequences = [decode_envelope(txs[0])["monotonic_seq"] for *_, txs in blocks]
    assert sequences == [1, 1, 1, 2, 2, 2, 3, 4, 4, 4, 5, 5, 5, 6]
    _, result = replay_chain(runner.pinned_membership, blocks)
    assert not result.rejected
    assert len([vote for vote in result.decisions if vote.abstain]) == 2
    (first, earlier), (second, later) = proofs
    verify_committed_mission(runner, first, earlier)
    verify_committed_mission(runner, second, later)
    with pytest.raises(ValueError, match="missing committed mission quorum"):
        verify_committed_mission(runner, second, earlier)
    with pytest.raises(ValueError, match="already approved"):
        verify_committed_mission(runner, first, later)
