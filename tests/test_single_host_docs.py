"""Keep deployment guidance aligned with the approved single-host target."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "name",
    [
        "agents.md",
        "MISSION.md",
        "README.md",
        "docs/PRODUCTION_READINESS_PLAN.md",
        "docs/CURRENT_STATE.md",
        "docs/SOURCE_CONSOLIDATED_BRIEF.md",
    ],
)
def test_single_host_guidance(name: str) -> None:
    page = ROOT / name
    body = " ".join(page.read_text(encoding="utf-8").split())
    assert "one machine only, including production" in body.lower()
    assert not re.search(
        r"first topology|(?:support|allow|plan for|migrate to) (?:a )?multi[- ](?:host|machine)"
        r"|(?:deploy|scale|spread validators) across (?:multiple|separate) (?:hosts|machines)",
        body,
        re.IGNORECASE,
    )
    for source in (
        "SPEC_SINGLE_HOST_LATTICE_MILESTONE.md",
        "OWNER_DECISIONS_D01_D05.md",
        "plans/2026-12-29-lattice-decentralization.md",
    ):
        target = ROOT / "docs" / source
        assert target.is_file()
        assert f"]({target.relative_to(page.parent).as_posix()})" in body


def test_single_host_contract_matches_runtime() -> None:
    from agency.lab.comet_agency_net import NetNode
    from agency.lab.comet_smoke import VALIDATOR_COUNT, NodeSpec
    from agency.peers.canonical import MAX_MEMBERS
    from agency.peers.membership import quorum_approvals_required

    spec = (ROOT / "docs/SPEC_SINGLE_HOST_LATTICE_MILESTONE.md").read_text(encoding="utf-8")
    plan = (ROOT / "docs/plans/2026-12-29-lattice-decentralization.md").read_text(encoding="utf-8")
    assert "one machine, including production" in spec
    assert "four local validator peers" in spec
    assert "## Persistent local runtime" in plan
    assert "## One-machine production design" in plan
    assert "Multi-machine deployment is outside product scope" in plan
    assert "agency.lab.local_runtime" in plan
    assert VALIDATOR_COUNT == MAX_MEMBERS == 4
    assert quorum_approvals_required(VALIDATOR_COUNT) == 3
    node = NodeSpec(0, "test", ROOT, 10001, 10002)
    app = NetNode(node, abci_port=10003, peer_id="", peer_log=ROOT, issuer_key=ROOT)
    for address in (node.p2p_laddr, node.rpc_laddr, node.rpc_url, app.abci_laddr):
        assert "://127.0.0.1:" in address
