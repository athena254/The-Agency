"""A lost journal update can be recovered only from the original committed votes."""

import base64
import hashlib
from pathlib import Path
from time import time_ns
from unittest.mock import Mock

import pytest

from agency.lab.comet_agency_net import AgencyNetRunner, agency_members, replay_chain
from agency.lab.mission import prepare
from agency.lab.mission_comet import commit_mission, recover_commit_height
from agency.peers.identities import PeerIdentity
from agency.peers.membership import derive_genesis_membership


def test_recover_height_without_resubmission(tmp_path: Path) -> None:
    runner = Mock(spec=AgencyNetRunner)
    runner.identities = [PeerIdentity.generate() for _ in range(4)]
    runner.pinned_membership = derive_genesis_membership(
        agency_members(runner.identities), policy_version="peer-policy/1"
    )
    pins = prepare(tmp_path, validators=runner.identities)
    blocks: list[tuple[int, str, int, list[bytes]]] = []
    index: dict[str, dict[str, object]] = {}

    def broadcast(node: int, wire: bytes) -> tuple[str, int]:
        height = len(blocks) + 1
        blocks.append((height, "shared", time_ns() // 1_000_000, [wire]))
        key = hashlib.sha256(wire).hexdigest().upper()
        index[key] = {
            "height": str(height),
            "tx_result": {"code": 0},
            "tx": base64.b64encode(wire).decode("ascii"),
        }
        return key, 0

    runner.broadcast_tx.side_effect = broadcast
    runner.commit_height.side_effect = lambda node, key, label: int(str(index[key]["height"]))
    runner.rpc.return_value.tx.side_effect = index.__getitem__
    runner.app_hash_oracle.side_effect = lambda phase, node, height: replay_chain(
        runner.pinned_membership, blocks[:height]
    )[1]
    expected = commit_mission(runner, tmp_path, pins)
    runner.reset_mock()
    assert recover_commit_height(runner, tmp_path, pins) == expected
    runner.compare_app_hash.assert_any_call("mission", expected + 1, range(4))

    runner.compare_app_hash.side_effect = ValueError("missing header")
    with pytest.raises(ValueError, match="missing header"):
        recover_commit_height(runner, tmp_path, pins)
    runner.compare_app_hash.side_effect = None
    first = next(iter(index))
    index[first]["tx"] = ""
    with pytest.raises(ValueError, match="invalid committed"):
        recover_commit_height(runner, tmp_path, pins)
    del index[first]
    with pytest.raises(KeyError):
        recover_commit_height(runner, tmp_path, pins)
    runner.broadcast_tx.assert_not_called()
    assert not (tmp_path / "effect.claim").exists()
