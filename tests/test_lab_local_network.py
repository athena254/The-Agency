"""Persistence and process ownership of the four-validator loopback lab."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from agency.lab.comet_agency_net import AgencyNetRunner
from agency.lab.comet_smoke import LabError
from agency.lab.local_network import local_network

_BINARY = Path(os.environ.get("AGENCY_LIVE_COMETBFT", ""))


def test_missing_home_is_never_initialized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AgencyNetRunner, "phase_version", lambda self: None)
    with (
        pytest.raises(LabError, match="missing validator state"),
        local_network(Path(__file__).resolve(), tmp_path, create=False),
    ):
        pytest.fail("started incomplete network")
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_SLICE_C") != "1" or not _BINARY.is_file(),
    reason="set AGENCY_LIVE_SLICE_C=1 and AGENCY_LIVE_COMETBFT to the pinned binary",
)
def test_reopen_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with local_network(_BINARY, tmp_path, create=True) as first:
        block = first.rpc(0).result("/block", {"height": "1"})["block_id"]
    assert all(not child.running() for child in [*first.processes.values(), *first.hosts.values()])
    with (
        pytest.raises(RuntimeError, match="mission interrupted"),
        local_network(_BINARY, tmp_path, create=False) as second,
    ):
        assert first.pinned_membership.root == second.pinned_membership.root
        for node in second.nodes:
            assert node.spec.node_id == first.nodes[node.index].spec.node_id
            assert second.rpc(node.index).result("/block", {"height": "1"})["block_id"] == block
        raise RuntimeError("mission interrupted")
    assert all(
        not child.running() for child in [*second.processes.values(), *second.hosts.values()]
    )
    partial: list[AgencyNetRunner] = []

    def interrupt(runner: AgencyNetRunner, index: int, what: str) -> None:
        partial.append(runner)
        raise RuntimeError("startup interrupted")

    monkeypatch.setattr(AgencyNetRunner, "wait_app_ready", interrupt)
    with (
        pytest.raises(RuntimeError, match="startup interrupted"),
        local_network(_BINARY, tmp_path, create=False),
    ):
        pytest.fail("startup unexpectedly completed")
    assert not partial[0].hosts[0].running()
    second.nodes[1].issuer_key.write_bytes(second.nodes[0].issuer_key.read_bytes())
    with (
        pytest.raises(LabError, match="do not match"),
        local_network(_BINARY, tmp_path, create=False),
    ):
        pytest.fail("started with a replaced issuer key")


def test_public_startup_keeps_keys_in_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from agency.lab import local_network as network

    def unexpected_key_read(home: Path) -> None:
        pytest.fail(f"supervisor read an issuer key from {home}")

    monkeypatch.setattr(network, "read_identity", unexpected_key_read)
    monkeypatch.setattr(network, "_check_homes", lambda runner: None)
    monkeypatch.setattr(AgencyNetRunner, "configure_homes", lambda runner: None)
    for index in range(4):
        (tmp_path / f"node{index}").mkdir()
    runner = AgencyNetRunner(Path(__file__), tmp_path, 600)
    runner.nodes = [MagicMock() for _ in range(4)]
    network._initialize(runner, create=True, public_only=True)
    original = [node.peer_id for node in runner.nodes]
    assert len(set(original)) == 4
    assert not runner.identities
    runner.nodes = [MagicMock() for _ in range(4)]
    network._initialize(runner, create=False, public_only=True)
    assert [node.peer_id for node in runner.nodes] == original
    assert not runner.identities
    (tmp_path / "node1/agency/issuer.key").write_bytes(
        (tmp_path / "node0/agency/issuer.key").read_bytes()
    )
    with pytest.raises(LabError, match="do not match"):
        network._initialize(runner, create=False, public_only=True)
    assert not runner.identities
