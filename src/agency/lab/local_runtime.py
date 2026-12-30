"""Persistent single-machine lab for the fixed count and signed factory draft fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.lab.comet_agency_net import AgencyNetRunner
from agency.lab.comet_smoke import Deadline, prepare_output_dir, validate_binary_arg
from agency.lab.local_network import local_network
from agency.lab.local_validator import collect
from agency.lab.mission import Handoff, prepare, resume
from agency.lab.mission_comet import commit_mission, recover_commit_height
from agency.lab.mission_decision import COUNT, DRAFT, AgentProposal, mission_scope
from agency.lab.mission_dependencies import downstream_agents
from agency.lattice.backends.sqlite import SQLiteLattice
from agency.lattice.governance import SignedBallot
from agency.lattice.models import utc_now
from agency.peers.canonical import MAX_AFFECTED_CONSUMERS
from agency.peers.identities import PeerIdentity
from agency.workflows.recovery import RecoverableLock


@contextmanager
def journal(root: Path) -> Iterator[sqlite3.Connection]:
    """Open only an initialized lab. A missing journal must never reset sequences."""
    with closing(
        sqlite3.connect((root / "runtime.db").resolve().as_uri() + "?mode=rw", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        yield db


def initialize(
    root: Path, roster: tuple[str, ...] | None = None, *, dependencies: Path | None = None
) -> None:
    if dependencies is not None and (roster is None or not dependencies.is_file()):
        raise ValueError("dependencies require a signed roster and existing Lattice database")
    if roster is not None:
        AgentProposal(roster, utc_now(), "", "").keys()
    prepare_output_dir(str(root))
    (root / "network").mkdir(mode=0o700)
    (root / "missions").mkdir()
    with closing(sqlite3.connect(root / "runtime.db")) as db:
        db.executescript("""
            CREATE TABLE installation (id INTEGER PRIMARY KEY CHECK(id=1), membership TEXT NOT NULL);
            CREATE TABLE missions (
                number INTEGER PRIMARY KEY AUTOINCREMENT,
                request TEXT UNIQUE NOT NULL, participants INTEGER NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', pins TEXT, height INTEGER,
                result INTEGER, error TEXT, action TEXT NOT NULL DEFAULT 'skill.execute'
            );
        """)
        if roster is not None:
            db.executescript("""
                CREATE TABLE roster (id INTEGER PRIMARY KEY CHECK(id=1), fingerprints TEXT NOT NULL);
                CREATE TABLE dispatches (ordinal INTEGER PRIMARY KEY AUTOINCREMENT, request TEXT UNIQUE NOT NULL);
                CREATE TABLE proposals (request TEXT PRIMARY KEY, deadline TEXT NOT NULL);
                CREATE TABLE votes (request TEXT, voter TEXT, ballot TEXT NOT NULL, PRIMARY KEY(request,voter));
            """)
            with db:
                db.execute("INSERT INTO roster VALUES (1, ?)", (json.dumps(roster),))
                if dependencies is not None:
                    db.execute("CREATE TABLE dependency_source (path TEXT NOT NULL)")
                    db.execute(
                        "INSERT INTO dependency_source VALUES (?)", (str(dependencies.resolve()),)
                    )
                    db.execute(
                        "CREATE TABLE electorates (request TEXT PRIMARY KEY, fingerprints TEXT NOT NULL)"
                    )
            return
    # Test keys only. Never put real agent credentials into this lab.
    keys = root / "fixture-keys.db"
    keys.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(keys)) as db:
        db.execute("CREATE TABLE voters (slot INTEGER PRIMARY KEY, peer TEXT UNIQUE, key BLOB)")


def _roster(db: sqlite3.Connection) -> tuple[str, ...] | None:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='roster'"
    ).fetchone():
        return None
    row = db.execute("SELECT fingerprints FROM roster").fetchone()
    if not row:
        raise ValueError("missing agent roster")
    return tuple(json.loads(row[0]))


def _affected(
    db: sqlite3.Connection,
    request: str,
    roster: tuple[str, ...],
    action: str,
    *,
    freeze: bool = False,
) -> tuple[str, ...]:
    tables = db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('dependency_source','electorates')"
    ).fetchone()[0]
    if not tables:
        return roster
    if tables != 2:
        raise ValueError("incomplete dependency journal")
    sources = db.execute("SELECT path FROM dependency_source").fetchall()
    if len(sources) != 1:
        raise ValueError("missing or ambiguous dependency source")
    keys = AgentProposal(roster, utc_now(), request, "").keys()
    owner = next(iter(keys))

    async def discover() -> list[str]:
        async with SQLiteLattice.read_snapshot(Path(sources[0][0])) as store:
            return await downstream_agents(store, request, mission_scope(action)[1], owner)

    consumers = set(asyncio.run(discover()))
    if not consumers.issubset(keys):
        raise ValueError("unregistered affected agent")
    affected = tuple(
        key.fingerprint for peer, key in keys.items() if peer == owner or peer in consumers
    )
    if freeze:
        db.execute("INSERT INTO electorates VALUES (?,?)", (request, json.dumps(affected)))
    else:
        saved = db.execute(
            "SELECT fingerprints FROM electorates WHERE request=?", (request,)
        ).fetchone()
        if not saved or tuple(json.loads(saved[0])) != affected:
            raise ValueError("affected agents changed, submit a new request")
    return affected


def proposal(db: sqlite3.Connection, request: str) -> AgentProposal:
    roster = _roster(db)
    row = (
        db.execute(
            "SELECT deadline, membership, missions.* FROM proposals JOIN missions USING(request) CROSS JOIN installation WHERE request=?",
            (request,),
        ).fetchone()
        if roster
        else None
    )
    if not row or not roster:
        raise ValueError("unknown signed request")
    action = dict(row).get("action", COUNT)
    return AgentProposal(
        _affected(db, request, roster, action),
        datetime.fromisoformat(row[0]),
        request,
        row[1],
        action,
    )


def _decode(raw: str) -> SignedBallot:
    fields = json.loads(raw)
    fields["evidence"] = tuple(fields["evidence"])
    return SignedBallot(**fields)


def signed_inputs(db: sqlite3.Connection, request: str) -> tuple[AgentProposal, list[SignedBallot]]:
    return proposal(db, request), [
        _decode(v[0])
        for v in db.execute("SELECT ballot FROM votes WHERE request=? ORDER BY voter", (request,))
    ]


def cast(root: Path, request: str, ballot: SignedBallot) -> None:
    with journal(root) as db, db:
        db.execute("BEGIN IMMEDIATE")
        item = proposal(db, request)
        wire = json.dumps(asdict(ballot), sort_keys=True)
        saved = db.execute(
            "SELECT ballot FROM votes WHERE request=? AND voter=?", (request, ballot.voter_id)
        ).fetchone()
        if utc_now() >= item.deadline:
            _expire(db)
            if saved and saved[0] == wire:
                return  # Acknowledge an exact retry without accepting a new vote.
            db.commit()  # Keep the expiry even though this vote is rejected.
            raise ValueError("expired proposal")
        item.verify([ballot])
        if saved:
            if saved[0] != wire:
                raise ValueError("conflicting ballot")
            return
        if (
            db.execute("SELECT state FROM missions WHERE request=?", (request,)).fetchone()[0]
            != "waiting"
        ):
            raise ValueError("voting closed")
        db.execute("INSERT INTO votes VALUES (?,?,?)", (request, ballot.voter_id, wire))
        if db.execute("SELECT count(*) FROM votes WHERE request=?", (request,)).fetchone()[
            0
        ] == len(item.fingerprints):
            db.execute("UPDATE missions SET state='pending' WHERE request=?", (request,))


def _expire(db: sqlite3.Connection) -> None:
    if _roster(db) is not None:
        db.execute(
            """UPDATE missions SET state='blocked',error='expired proposal'
            WHERE state IN ('waiting','pending')
            AND request IN (SELECT request FROM proposals WHERE deadline<=?)""",
            (utc_now().isoformat(),),
        )


def submit(
    root: Path, request: str, participants: int | None = None, *, action: str = COUNT
) -> None:
    """Idempotently queue a fixed fixture. No votes or validator secrets accepted."""
    if not request.strip() or len(request) > 128:
        raise ValueError("invalid request id")
    with journal(root) as db, db:
        db.execute("BEGIN IMMEDIATE")
        roster = _roster(db)
        if action not in (COUNT, DRAFT) or (action == DRAFT and roster is None):
            raise ValueError("unsupported action or missing signed roster")
        # Older journals contain count missions only. Upgrade with the submission transaction.
        if not any(col[1] == "action" for col in db.execute("PRAGMA table_info(missions)")):
            db.execute(
                "ALTER TABLE missions ADD COLUMN action TEXT NOT NULL DEFAULT 'skill.execute'"
            )
        row = db.execute(
            "SELECT participants, action FROM missions WHERE request=?", (request,)
        ).fetchone()
        if row and row["action"] != action:
            raise ValueError("request already pinned to another action")
        if roster is not None:
            roster = _affected(db, request, roster, action, freeze=not row)
        if participants is None:
            participants = len(roster) if roster is not None else 4
        if (
            type(participants) is not int
            or not 2 <= participants <= MAX_AFFECTED_CONSUMERS
            or (roster is not None and participants != len(roster))
        ):
            raise ValueError("invalid participant count")
        _expire(db)
        if row:
            if row[0] != participants:
                raise ValueError("request already pinned to another roster size")
            return
        if (
            db.execute(
                "SELECT count(*) FROM missions WHERE state IN ('pending','waiting')"
            ).fetchone()[0]
            >= 200
        ):
            raise RuntimeError("lab queue full")
        if roster is not None:
            if not db.execute("SELECT 1 FROM installation").fetchone():
                raise ValueError("installation not ready")
            db.execute(
                "INSERT INTO proposals VALUES (?,?)",
                (request, (utc_now() + timedelta(minutes=15)).isoformat()),
            )
        db.execute(
            "INSERT INTO missions(request,participants,state,action) VALUES (?,?,?,?)",
            (request, participants, "waiting" if roster is not None else "pending", action),
        )


def _voters(root: Path, count: int) -> list[PeerIdentity]:
    with (
        closing(
            sqlite3.connect((root / "fixture-keys.db").resolve().as_uri() + "?mode=rw", uri=True)
        ) as db,
        db,
    ):
        voters: list[PeerIdentity] = []
        for slot, peer, raw in db.execute("SELECT * FROM voters ORDER BY slot LIMIT ?", (count,)):
            voter = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))
            if slot != len(voters) or voter.peer_id != peer:
                raise ValueError("fixture identity mismatch")
            voters.append(voter)
        while len(voters) < count:
            voter = PeerIdentity.generate()
            db.execute(
                "INSERT INTO voters VALUES (?, ?, ?)",
                (len(voters), voter.peer_id, voter.key.private_bytes_raw()),
            )
            voters.append(voter)
        return voters


def _dispatch(
    root: Path,
    db: sqlite3.Connection,
    runner: AgencyNetRunner,
    pool: ThreadPoolExecutor,
    workers: int,
) -> bool:
    # Serialize consensus submissions in dispatch order. Only independent
    # post-commit work goes to the bounded worker pool.
    with db:
        _expire(db)
    rows = db.execute(
        """SELECT * FROM missions WHERE state IN ('ready','pending','committing')
                         ORDER BY number LIMIT ?""",
        (workers,),
    ).fetchall()
    if not rows:
        return False
    runner.deadline = Deadline(600.0, clock=runner.hooks.monotonic)
    runner.rpcs.clear()
    jobs = {}
    # Evidence is in the chain and mission logs. Bound diagnostic memory in watch mode.
    runner.oracle.clear()
    runner.app_hash.clear()
    for row in rows:
        number = row["number"]
        path = root / "missions" / str(number)
        if (root / "stop.requested").exists():
            break
        try:
            signed_mode = _roster(db) is not None
            sequence_base = 3 * (number - 1)
            with db:
                if row["state"] == "pending":
                    # Earlier work in this batch may have consumed the remaining time.
                    if signed_mode:
                        db.execute("BEGIN IMMEDIATE")
                        _expire(db)
                    claimed = db.execute(
                        "UPDATE missions SET state='preparing' WHERE number=? AND state='pending'",
                        (number,),
                    )
                    if not claimed.rowcount:
                        continue
                    if signed_mode:
                        db.execute("INSERT INTO dispatches(request) VALUES (?)", (row["request"],))
                if signed_mode:
                    # A late vote can release an older request after a newer one.
                    ordinal = db.execute(
                        "SELECT ordinal FROM dispatches WHERE request=?", (row["request"],)
                    ).fetchone()
                    if not ordinal:
                        raise ValueError("missing dispatch sequence")
                    sequence_base = 3 * (ordinal[0] - 1)
            if row["state"] == "pending":
                signed = None
                if signed_mode:
                    signed = signed_inputs(db, row["request"])
                    collect(root, number)
                pins = prepare(
                    path,
                    validators=None if signed_mode else runner.identities,
                    sequence_base=sequence_base,
                    participant_count=row["participants"],
                    participants=None if signed_mode else _voters(root, row["participants"]),
                    signed=signed,
                )
                with db:
                    db.execute(
                        "UPDATE missions SET state='committing', pins=? WHERE number=?",
                        (json.dumps(asdict(pins)), number),
                    )
                height = commit_mission(runner, path, pins)
                with db:
                    db.execute(
                        "UPDATE missions SET state='ready', height=? WHERE number=?",
                        (height, number),
                    )
            else:
                pins = Handoff(**json.loads(row["pins"]))
                height = row["height"]
            if (
                pins.requires_commit is not True
                or pins.sequence_base != sequence_base
                or pins.action != (dict(row).get("action", COUNT))
            ):
                raise ValueError("invalid persistent handoff")
            if (
                signed_mode
                and pins.decision_id != "prop_" + proposal(db, row["request"]).evidence()[:32]
            ):
                raise ValueError("signed request mismatch")
            if row["state"] == "committing":
                height = recover_commit_height(runner, path, pins)
                with db:
                    db.execute(
                        "UPDATE missions SET state='ready', height=? WHERE number=?",
                        (height, number),
                    )
            jobs[number] = pool.submit(resume, path, pins, runner=runner, height=height)
        except Exception as exc:  # noqa: BLE001 - isolate failed missions without retrying effects
            _block(db, number, exc)
    for number, job in jobs.items():
        try:
            result = job.result()
        except Exception as exc:  # noqa: BLE001 - isolate failed missions without retrying effects
            _block(db, number, exc)
        else:
            with db:
                db.execute(
                    "UPDATE missions SET state='complete', result=? WHERE number=?",
                    (result, number),
                )
    return True


def _block(db: sqlite3.Connection, number: int, error: Exception) -> None:
    with db:
        db.execute(
            "UPDATE missions SET state='blocked', error=? WHERE number=?",
            (type(error).__name__, number),
        )


def run(
    root: Path,
    binary: Path,
    *,
    create: bool = False,
    workers: int = 2,
    watch: bool = False,
    roster: tuple[str, ...] | None = None,
    dependencies: Path | None = None,
) -> None:
    """One local supervisor per installation. It never substitutes for a vote."""
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("expected 1 to 8 workers")
    binary = validate_binary_arg(str(binary))
    if create:
        initialize(root, roster, dependencies=dependencies)
    elif roster is not None or dependencies is not None:
        raise ValueError("roster is fixed at creation")
    with journal(root) as check:
        signed_mode = _roster(check) is not None
        if signed_mode == (root / "fixture-keys.db").is_file():
            raise ValueError("lab identity store mismatch")
    lock = RecoverableLock(str(root / "runtime.db"))
    if not lock.acquire():
        raise RuntimeError("local runtime already active")
    try:
        with (
            journal(root) as db,
            local_network(
                binary, root / "network", create=create, public_only=signed_mode
            ) as runner,
        ):
            if signed_mode and len(runner.identities):
                raise ValueError("signed supervisor received validator keys")
            membership = runner.pinned_membership.root
            with db:
                if create:
                    db.execute("INSERT INTO installation VALUES (1, ?)", (membership,))
                saved = db.execute("SELECT membership FROM installation").fetchone()
                if not saved or saved[0] != membership:
                    raise ValueError("installation membership mismatch")
                db.execute("""UPDATE missions SET state='blocked', error='interrupted before proof'
                              WHERE state = 'preparing'""")
            with ThreadPoolExecutor(max_workers=workers) as pool:
                while not (root / "stop.requested").exists():
                    if not _dispatch(root, db, runner, pool, workers):
                        if not watch:
                            break
                        time.sleep(0.5)
    finally:
        lock.release()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("run")
    start.add_argument("--binary", type=Path, required=True)
    start.add_argument("--create", action="store_true")
    start.add_argument("--roster", type=Path)
    start.add_argument(
        "--dependencies",
        type=Path,
        help="existing local lab Lattice database for signed voter discovery",
    )
    start.add_argument("--watch", action="store_true")
    start.add_argument("--workers", type=int, default=2)
    add = actions.add_parser("submit")
    add.add_argument("request")
    add.add_argument("--participants", type=int)
    add.add_argument("--action", dest="mission_action", choices=(COUNT, DRAFT), default=COUNT)
    actions.add_parser("proposal").add_argument("request")
    vote = actions.add_parser("vote")
    vote.add_argument("request")
    vote.add_argument("ballot", type=Path)
    actions.add_parser("status")
    args = parser.parse_args()
    if args.action == "run":
        roster = None
        if args.roster is not None:
            data = json.loads(args.roster.read_bytes())
            if not isinstance(data, list) or not all(isinstance(fp, str) for fp in data):
                raise ValueError("expected public fingerprint array")
            roster = tuple(data)
        run(
            args.root,
            args.binary,
            create=args.create,
            watch=args.watch,
            workers=args.workers,
            roster=roster,
            dependencies=args.dependencies,
        )
    elif args.action == "proposal":
        with journal(args.root) as db:
            item = proposal(db, args.request)
            print(json.dumps(item.payload()))
    elif args.action == "vote":
        cast(args.root, args.request, _decode(args.ballot.read_text(encoding="utf-8-sig")))
    elif args.action == "submit":
        submit(args.root, args.request, args.participants, action=args.mission_action)
    else:
        with journal(args.root) as db:
            for row in db.execute("SELECT * FROM missions ORDER BY number"):
                fields = ("request", "participants", "state", "height", "result", "error")
                status = {key: row[key] for key in fields}
                status["action"] = dict(row).get("action", COUNT)
                print(json.dumps(status))


if __name__ == "__main__":
    main()
