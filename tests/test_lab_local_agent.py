import json
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agency.lab import local_agent, local_runtime
from agency.lab.mission_decision import AgentProposal, count_digest
from agency.lattice.models import utc_now
from agency.peers.identities import PeerIdentity


def _policy(root: Path, agent: PeerIdentity, item: AgentProposal, decision: str) -> None:
    (root / "agent.key").write_bytes(agent.key.private_bytes_raw())
    (root / "policy.json").write_text(
        json.dumps(
            {
                "voter_id": agent.peer_id,
                "fingerprints": item.fingerprints,
                "membership": item.membership,
                "request": item.request,
                "skill_execution": count_digest(),
                "decision": decision,
            }
        ),
        encoding="utf-8",
    )


def test_independent_votes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    agents = [PeerIdentity.generate() for _ in range(3)]
    root = tmp_path / "lab"
    local_runtime.initialize(root, tuple(a.fingerprint for a in agents))
    with local_runtime.journal(root) as db, db:
        db.execute("INSERT INTO installation VALUES (1,?)", ("f" * 64,))
    local_runtime.submit(root, "fixture")
    with local_runtime.journal(root) as db:
        item = local_runtime.proposal(db, "fixture")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["runtime", "--root", str(root), "proposal", "fixture"])
    local_runtime.main()
    Path("proposal.json").write_text(capsys.readouterr().out, encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["agent", "--key", "agent.key", "--policy", "policy.json", "proposal.json"]
    )
    for agent, decision in zip(agents, ("approve", "deny", "abstain"), strict=True):
        _policy(tmp_path, agent, item, decision)
        local_agent.main()
        ballot = local_runtime._decode(capsys.readouterr().out)
        assert ballot.voter_id == agent.peer_id and ballot.decision == decision
        local_runtime.cast(root, "fixture", ballot)
    with local_runtime.journal(root) as db:
        assert db.execute("SELECT state FROM missions").fetchone()[0] == "pending"


def test_agent_refuses_untrusted_input(tmp_path: Path) -> None:
    owner, voter = PeerIdentity.generate(), PeerIdentity.generate()
    item = AgentProposal(
        (owner.fingerprint, voter.fingerprint),
        utc_now() + timedelta(minutes=5),
        "fixture",
        "f" * 64,
    )
    key, policy, proposal = (tmp_path / f for f in ("agent.key", "policy.json", "proposal.json"))
    _policy(tmp_path, voter, item, "approve")
    payload = item.payload()
    for bad in (
        replace(item, request="other").payload(),
        replace(item, membership="0" * 64).payload(),
        replace(item, fingerprints=item.fingerprints[::-1]).payload(),
        replace(item, deadline=utc_now()).payload(),
        replace(item, deadline=utc_now() + timedelta(hours=1)).payload(),
        dict(payload, text="other"),
        dict(payload, skill_execution="0" * 64),
        dict(payload, evidence=[]),
        dict(payload, policy={"proposal_version": True}),
        dict(payload, decision="approve"),
    ):
        proposal.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError):
            local_agent.review(key, policy, proposal)
    proposal.write_text('{"request":"other",' + json.dumps(payload)[1:], encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        local_agent.review(key, policy, proposal)
    proposal.write_text(json.dumps(payload), encoding="utf-8")
    key.write_bytes(owner.key.private_bytes_raw())
    with pytest.raises(ValueError, match="voter"):
        local_agent.review(key, policy, proposal)
    _policy(tmp_path, PeerIdentity.generate(), item, "approve")
    with pytest.raises(ValueError, match="voter"):
        local_agent.review(key, policy, proposal)
    _policy(tmp_path, voter, item, "override")
    with pytest.raises(ValueError, match="policy"):
        local_agent.review(key, policy, proposal)


@pytest.mark.parametrize("decision", ["approve", "deny", "abstain"])
def test_draft_policy_binds_exact_action_and_blueprint(tmp_path: Path, decision: str) -> None:
    from agency.lab.mission_factory import draft_digest

    owner, voter = PeerIdentity.generate(), PeerIdentity.generate()
    draft = AgentProposal(
        (owner.fingerprint, voter.fingerprint),
        utc_now() + timedelta(minutes=5),
        "fixture",
        "f" * 64,
        action="factory.create",
    )
    count = replace(draft, action="skill.execute")
    key, policy, proposal = (tmp_path / f for f in ("agent.key", "policy.json", "proposal.json"))
    _policy(tmp_path, voter, count, decision)
    data = draft.payload()
    proposal.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="policy"):
        local_agent.review(key, policy, proposal)
    pins = json.loads(policy.read_bytes())
    del pins["skill_execution"]
    pins["factory_creation"] = draft_digest()
    for bad in (
        pins,
        dict(pins, action="factory.activate"),
        dict(pins, action="factory.create", skill_execution=count_digest()),
        dict(pins, action="factory.create", factory_creation=count_digest()),
    ):
        policy.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError, match="policy"):
            local_agent.review(key, policy, proposal)
    pins["action"] = "factory.create"
    policy.write_text(json.dumps(pins), encoding="utf-8")
    ballot = local_agent.review(key, policy, proposal)
    assert ballot.decision == decision
    draft.verify([ballot])
    with pytest.raises(ValueError):
        count.verify([ballot])
    for altered in (
        count.payload(),
        dict(data, action="factory.activate"),
        dict(data, blueprint={"name": "substituted"}),
        dict(data, factory_creation=count_digest()),
    ):
        proposal.write_text(json.dumps(altered), encoding="utf-8")
        with pytest.raises(ValueError, match="policy"):
            local_agent.review(key, policy, proposal)
