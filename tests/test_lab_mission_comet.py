"""Opt-in replay of the mission's actual ballots on four disposable CometBFT nodes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agency.lab.comet_agency_net import AgencyNetRunner
from agency.lab.comet_smoke import stop_all
from agency.lab.mission import prepare, resume
from agency.lab.mission_comet import commit_mission

_BINARY = os.environ.get("AGENCY_LIVE_COMETBFT", "")


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_SLICE_C") != "1" or not Path(_BINARY).is_file(),
    reason="set AGENCY_LIVE_SLICE_C=1 and AGENCY_LIVE_COMETBFT to the pinned binary",
)
@pytest.mark.parametrize("participant_count", [4, 5, 10, 50, 100, 1000])
def test_mission_votes_commit_across_four_nodes(tmp_path: Path, participant_count: int) -> None:
    output = tmp_path / "network"
    output.mkdir()
    mission = tmp_path / "mission"
    runner = AgencyNetRunner(Path(_BINARY), output, 300.0)
    try:
        runner.phase_version()
        runner.phase_testnet()
        runner.phase_identity()
        runner.phase_start4()
        pins = prepare(mission, validators=runner.identities, participant_count=participant_count)
        assert len(json.loads((mission / "mission-keys.json").read_bytes())) == participant_count
        assert len(runner.identities) == 4
        assert not set(json.loads((mission / "mission-keys.json").read_bytes())).intersection(
            peer.fingerprint for peer in runner.identities
        )
        assert pins.membership_root == runner.pinned_membership.root
        height = commit_mission(runner, mission, pins)
        with pytest.raises(ValueError, match="missing committed mission quorum"):
            resume(mission, pins, runner=runner, height=height - 1)
        assert not (mission / "effect.claim").exists()
        assert resume(mission, pins, runner=runner, height=height) == 13
        claim = json.loads((mission / "effect.claim").read_text(encoding="utf-8"))
        assert claim["root"] == pins.membership_root
    finally:
        nodes = stop_all(list(runner.processes.values()))
        hosts = stop_all(list(runner.hosts.values()))
        assert nodes["confirmed_stopped"] and hosts["confirmed_stopped"]
        assert not nodes["errors"] and not hosts["errors"]
