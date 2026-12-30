"""One-shot local application validator for signed lab requests."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time_ns

from agency.lab.comet_agency_net import AGENCY_GENESIS_NAME, proposal_id
from agency.lab.local_network import read_identity
from agency.lab.mission_decision import _POLICY, _project
from agency.lab.mission_quorum import _FILE, _authority, _proposal, _registration
from agency.lattice.governance import evaluate_decision


def _keys(root: Path) -> list[str]:
    genesis = json.loads((root / "network" / AGENCY_GENESIS_NAME).read_bytes())
    return [m["public_key"] for m in genesis["members"]]


def review(root: Path, number: int, index: int) -> list[str]:
    """Derive approval and marker targets and sequences locally from the journal."""
    from agency.lab.local_runtime import journal, signed_inputs

    keys = _keys(root)
    authority = _authority(keys)
    if index not in range(4):
        raise ValueError("unknown validator")
    with journal(root) as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT request,ordinal FROM missions JOIN dispatches USING(request)
               WHERE number=? AND state='preparing'""",
            (number,),
        ).fetchone()
        if not row:
            raise ValueError("no active dispatch")
        proposal, ballots = signed_inputs(db, row["request"])
    if proposal.membership != authority.membership.root:
        raise ValueError("unexpected validator membership")
    proposal.verify(ballots)
    agents = proposal.keys()
    owner, *consumers = agents
    if len(ballots) != len(agents) or {b.voter_id for b in ballots} != set(agents):
        raise ValueError("incomplete agent votes")
    decision = "prop_" + proposal.evidence()[:32]
    outcome = evaluate_decision(
        _POLICY,
        _project(agents, owner, consumers, proposal.action),
        ballots,
        proposal.deadline,
        decision_id=decision,
    )
    if not outcome.granted:
        raise ValueError("community approval missing")
    signer = read_identity(root / "network" / f"node{index}")
    if signer.fingerprint != keys[index]:
        raise ValueError("wrong validator key")
    now = time_ns() // 1_000_000
    base = (row["ordinal"] - 1) * 3
    targets = (_registration(decision), _proposal(decision), proposal_id(f"mission-end:{decision}"))
    return [
        authority.make_ballot(
            signer,
            target,
            "abstain" if offset == 3 else "approve",
            monotonic_seq=base + offset,
            issued_at_ms=now,
            expires_at_ms=min(now + 900_000, int(proposal.deadline.timestamp() * 1000)),
        ).decode()
        for offset, target in enumerate(targets, 1)
    ]


def collect(root: Path, number: int) -> None:
    """A missing reviewer cannot supply a vote. Both records are replayed before commit."""

    def ask(index: int) -> list[str] | None:
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agency.lab.local_validator",
                    str(root),
                    str(number),
                    str(index),
                ],
                capture_output=True,
                timeout=60,
                check=True,
            )
            review_result = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        if (
            isinstance(review_result, list)
            and len(review_result) == 3
            and all(isinstance(b, str) for b in review_result)
        ):
            return review_result
        return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        reviews = [review_result for review_result in pool.map(ask, range(4)) if review_result]
    if len(reviews) < 3:
        raise ValueError("validator quorum missing")
    path = root / "missions" / str(number)
    path.mkdir()
    keys = _keys(root)
    now = time_ns() // 1_000_000
    with (path / "mission-end.json").open("xb") as marker:
        marker.write(reviews[0][2].encode("utf-8"))
    for stage, name in enumerate(("registration.json", _FILE)):
        with (path / name).open("x", encoding="utf-8") as file:
            json.dump(
                {
                    "keys": keys,
                    "ballots": [review_result[stage] for review_result in reviews[:3]],
                    "time_ms": now,
                },
                file,
            )


if __name__ == "__main__":
    print(json.dumps(review(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))))
