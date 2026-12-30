import asyncio
import os
from dataclasses import replace
from pathlib import Path

import pytest

from agency.lab.local_runtime import cast, initialize, journal, proposal, run, submit
from agency.lab.mission_decision import RESOURCE, AgentProposal
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.ballot_verifier import sign_ballot
from agency.lattice.governance import SignedBallot
from agency.lattice.models import EdgeType, NodeType
from agency.peers.identities import PeerIdentity


def vote(agent: PeerIdentity, item: AgentProposal, decision: str = "approve") -> SignedBallot:
    evidence = item.evidence()
    return sign_ballot(
        agent,
        proposal_id="prop_" + evidence[:32],
        policy_version="lattice-policy/1",
        proposal_version=1,
        decision=decision,
        sequence=1,
        idempotency_key=agent.peer_id + ":1",
        evidence=(evidence,),
    )


def graph_fixture(path: Path, agents: list[PeerIdentity], requests: tuple[str, ...]) -> None:
    from agency.lab.mission_dependencies import record_dependencies

    async def write() -> None:
        store = SQLiteLattice(str(path))
        await store.initialize()
        try:
            for request in requests:
                await record_dependencies(
                    store, request, RESOURCE, agents[0].peer_id, [a.peer_id for a in agents[1:]]
                )
        finally:
            await store.close()

    asyncio.run(write())


def test_public_votes(tmp_path: Path) -> None:
    agents = [PeerIdentity.generate() for _ in range(3)]
    initialize(tmp_path, tuple(a.public.fingerprint for a in agents))
    assert not (tmp_path / "fixture-keys.db").exists()
    with journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1,'test')")
    submit(tmp_path, "first")
    submit(tmp_path, "second")
    with journal(tmp_path) as db:
        item = proposal(db, "first")
    ballot = vote(agents[0], item)
    cast(tmp_path, "first", ballot)
    cast(tmp_path, "first", ballot)
    with pytest.raises(ValueError, match="conflicting"):
        cast(tmp_path, "first", vote(agents[0], item, "deny"))
    for bad in [
        vote(PeerIdentity.generate(), item),
        replace(ballot, decision="deny"),
        vote(agents[1], replace(item, membership="other")),
    ]:
        with pytest.raises(ValueError, match="invalid"):
            cast(tmp_path, "first", bad)
    with pytest.raises(ValueError, match="invalid"):
        cast(tmp_path, "second", ballot)
    cast(tmp_path, "first", vote(agents[1], item))
    with journal(tmp_path) as db, db:
        assert (
            db.execute("SELECT state FROM missions WHERE request='first'").fetchone()[0]
            == "waiting"
        )
        db.execute(
            "UPDATE proposals SET deadline='2000-01-01T00:00:00+00:00' WHERE request='second'"
        )
    cast(tmp_path, "first", vote(agents[2], item))
    submit(tmp_path, "third")
    with journal(tmp_path) as db:
        assert [r[0] for r in db.execute("SELECT state FROM missions ORDER BY number")] == [
            "pending",
            "blocked",
            "waiting",
        ]


_BINARY = os.environ.get("AGENCY_LIVE_COMETBFT", "")


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_SLICE_C") != "1" or not Path(_BINARY).is_file(),
    reason="opt-in local CometBFT runtime",
)
def test_signed_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from agency.lab import local_network
    from agency.lab.local_issuer import issue

    def reject_key_read(home: Path) -> PeerIdentity:
        pytest.fail(f"supervisor loaded a validator key from {home}")

    monkeypatch.setattr(local_network, "read_identity", reject_key_read)
    agents = [PeerIdentity.generate() for _ in range(5)]
    requests = ("missing", "deny", "approve", "changed")
    source = tmp_path / "graph.db"
    graph_fixture(source, agents, requests)
    tmp_path = tmp_path / "runtime"
    directory = [*agents, PeerIdentity.generate()]
    run(
        tmp_path,
        Path(_BINARY),
        create=True,
        roster=tuple(a.public.fingerprint for a in directory),
        dependencies=source,
    )
    from agency.consensus.grants import ExecutionGrant
    from agency.lab import local_issuer
    from agency.lab.local_agent import review
    from agency.lab.mission import Handoff
    from agency.lab.mission_decision import count_digest

    request_grant = local_issuer.request_grant

    def change_after_grant(path: Path, pins: Handoff) -> ExecutionGrant:
        grant = request_grant(path, pins)
        if path.name == "4":
            asyncio.run(append_child(source, agents[1].peer_id, "changed", directory[-1].peer_id))
        return grant

    monkeypatch.setattr(local_issuer, "request_grant", change_after_grant)
    for request in requests:
        submit(tmp_path, request)
        with journal(tmp_path) as db:
            item = proposal(db, request)
        assert item.fingerprints == tuple(a.fingerprint for a in agents)
        offered = source.parent / "proposal.json"
        offered.write_text(json.dumps(item.payload()), encoding="utf8")
        for agent in agents[:-1] if request == "missing" else agents:
            key = source.parent / (agent.peer_id + ".key")
            key.write_bytes(agent.key.private_bytes_raw())
            policy = key.with_suffix(".json")
            policy.write_text(
                json.dumps(
                    {
                        "voter_id": agent.peer_id,
                        "request": request,
                        "membership": item.membership,
                        "fingerprints": [a.fingerprint for a in agents],
                        "skill_execution": count_digest(),
                        "decision": "deny" if request == "deny" else "approve",
                    }
                ),
                encoding="utf8",
            )
            cast(tmp_path, request, review(key, policy, offered))
    run(tmp_path, Path(_BINARY))
    with journal(tmp_path) as db:
        assert [
            tuple(r) for r in db.execute("SELECT state,result,error FROM missions ORDER BY number")
        ][:3] == [("waiting", None, None), ("blocked", None, "ValueError"), ("complete", 13, None)]
        assert (
            db.execute("SELECT state FROM missions WHERE request='changed'").fetchone()[0]
            == "blocked"
        )
    changed = tmp_path / "missions" / "4"
    assert (changed / "effect.claim").exists()
    assert not (changed / "count.txt").exists()
    with journal(tmp_path) as db:
        late = proposal(db, "missing")
    cast(tmp_path, "missing", vote(agents[-1], late))
    run(tmp_path, Path(_BINARY))
    with journal(tmp_path) as db:
        assert tuple(
            db.execute("SELECT state,result FROM missions WHERE request='missing'").fetchone()
        ) == ("complete", 13)

    completed = [tmp_path / "missions" / str(number) for number in (3, 1)]
    issuers = [json.loads((path / "effect.claim").read_bytes())["issuer"] for path in completed]
    assert len(set(issuers)) == 2
    for path in completed:
        with pytest.raises(ValueError, match="not ready"):
            issue(path)


def test_cli_signed_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    from dataclasses import asdict
    from unittest.mock import patch

    from agency.lab.local_runtime import main

    def cli(*args: str) -> None:
        monkeypatch.setattr("sys.argv", ["runtime", "--root", str(tmp_path / "lab"), *args])
        main()

    agents = [PeerIdentity.generate() for _ in range(2)]
    roster = tmp_path / "public.json"
    roster.write_text(json.dumps([a.public.fingerprint for a in agents]))
    with patch("agency.lab.local_runtime.local_network") as network:
        network.return_value.__enter__.return_value.pinned_membership.root = "pinned"
        cli("run", "--create", "--binary", str(Path(__file__).resolve()), "--roster", str(roster))
    cli("submit", "first")
    cli("proposal", "first")
    message = json.loads(capsys.readouterr().out)
    with journal(tmp_path / "lab") as db:
        item = proposal(db, "first")
    assert message["evidence"] == [item.evidence()]
    path = tmp_path / "vote.json"
    for agent in agents:
        path.write_text(json.dumps(asdict(vote(agent, item))), encoding="utf-8-sig")
        cli("vote", "first", str(path))
    cli("status")
    assert json.loads(capsys.readouterr().out)["state"] == "pending"


def test_validator_reviews(tmp_path: Path) -> None:
    import json

    from agency.lab.comet_agency_net import (
        AGENCY_GENESIS_NAME,
        agency_genesis_payload,
        agency_members,
        issuer_key_text,
    )
    from agency.lab.local_validator import collect, review
    from agency.lab.mission_quorum import replay_registration, require_approval, validator_root

    agents = [PeerIdentity.generate() for _ in range(2)]
    validators = [PeerIdentity.generate() for _ in range(4)]
    initialize(tmp_path, tuple(a.fingerprint for a in agents))
    net = tmp_path / "network"
    (net / AGENCY_GENESIS_NAME).write_text(
        json.dumps(agency_genesis_payload(agency_members(validators)))
    )
    for index, signer in enumerate(validators):
        home = net / f"node{index}" / "agency"
        home.mkdir(parents=True)
        (home / "issuer.key").write_text(issuer_key_text(signer))
    membership = validator_root(validators)
    with journal(tmp_path) as db, db:
        db.execute("INSERT INTO installation VALUES (1,?)", (membership,))
    submit(tmp_path, "review")
    with journal(tmp_path) as db:
        item = proposal(db, "review")
    with pytest.raises(ValueError, match="active dispatch"):
        review(tmp_path, 1, 0)
    for agent in agents:
        cast(tmp_path, "review", vote(agent, item))
    with journal(tmp_path) as db, db:
        db.execute("UPDATE missions SET state='preparing'")
        db.execute("INSERT INTO dispatches(request) VALUES ('review')")
    wrong = net / "node0/agency/issuer.key"
    wrong.write_text(issuer_key_text(validators[1]))
    with pytest.raises(ValueError, match="wrong validator"):
        review(tmp_path, 1, 0)
    other = net / "node1/agency/issuer.key"
    other.write_text(issuer_key_text(validators[2]))
    with pytest.raises(ValueError, match="quorum missing"):
        collect(tmp_path, 1)
    path = tmp_path / "missions/1"
    assert not path.exists()
    other.write_text(issuer_key_text(validators[1]))
    collect(tmp_path, 1)
    decision = "prop_" + item.evidence()[:32]
    replay_registration(path, decision, membership)
    require_approval(path, decision, expected_root=membership)
    with journal(tmp_path) as db, db:
        db.execute("DELETE FROM votes WHERE voter=?", (agents[0].peer_id,))
    with pytest.raises(ValueError, match="incomplete"):
        review(tmp_path, 1, 1)


@pytest.mark.parametrize(
    "address", ["tcp://0.0.0.0:26657", "tcp://127.0.0.1:26657", "tcp://127.0.0.1:65536"]
)
def test_issuer_rejects_invalid_or_duplicate_rpc(tmp_path: Path, address: str) -> None:
    import json

    from agency.lab.comet_agency_net import (
        AGENCY_GENESIS_NAME,
        agency_genesis_payload,
        agency_members,
    )
    from agency.lab.local_issuer import _reader

    validators = [PeerIdentity.generate() for _ in range(4)]
    (tmp_path / AGENCY_GENESIS_NAME).write_text(
        json.dumps(agency_genesis_payload(agency_members(validators)))
    )
    for index, endpoint in enumerate(("tcp://127.0.0.1:26657", address)):
        config = tmp_path / f"node{index}/config"
        config.mkdir(parents=True)
        (config / "config.toml").write_text(f'[rpc]\nladdr = "{endpoint}"\n')
    with pytest.raises(ValueError, match="distinct local"):
        _reader(tmp_path)


async def append_child(source: Path, parent_id: str, request: str, peer: str) -> None:
    store = SQLiteLattice(str(source))
    await store.initialize()
    try:
        scope = {"mission": request, "resource": RESOURCE}
        (parent,) = await store.find_nodes(NodeType.TASK, {**scope, "agent_id": parent_id})
        child = await store.create_node(
            NodeType.TASK, {**scope, "agent_id": peer, "task_id": f"{request}:{peer}"}
        )
        await store.add_edge(child, parent["id"], EdgeType.DEPENDS_ON)
    finally:
        await store.close()


def test_freeze_transitive_voters(tmp_path: Path) -> None:
    from agency.lab.local_runtime import signed_inputs

    agents = [PeerIdentity.generate() for _ in range(4)]
    source = tmp_path / "graph.db"
    root = tmp_path / "runtime"
    graph_fixture(source, agents[:2], ("first", "second"))
    initialize(root, tuple(a.fingerprint for a in agents), dependencies=source)
    with journal(root) as db, db:
        db.execute("INSERT INTO installation VALUES (1,'test')")

    asyncio.run(append_child(source, agents[1].peer_id, "first", agents[2].peer_id))
    asyncio.run(append_child(source, agents[1].peer_id, "second", PeerIdentity.generate().peer_id))
    with pytest.raises(ValueError, match="unregistered"):
        submit(root, "second")
    with pytest.raises(ValueError, match="producer"):
        submit(root, "unknown")
    with pytest.raises(ValueError, match="participant"):
        submit(root, "first", 2)
    submit(root, "first")
    submit(root, "first")
    with journal(root) as db:
        item = proposal(db, "first")
        assert tuple(item.keys()) == tuple(a.peer_id for a in agents[:3])
        assert db.execute("SELECT COUNT(*) FROM electorates").fetchone()[0] == 1
    with pytest.raises(ValueError, match="invalid"):
        cast(root, "first", vote(agents[3], item))
    for agent in agents[:3]:
        cast(root, "first", vote(agent, item))
    asyncio.run(append_child(source, agents[1].peer_id, "first", agents[3].peer_id))
    with journal(root) as db, pytest.raises(ValueError, match="affected agents changed"):
        signed_inputs(db, "first")
    source.rename(tmp_path / "absent.db")
    with journal(root) as db, pytest.raises(FileNotFoundError):
        proposal(db, "first")
    assert not source.exists()
