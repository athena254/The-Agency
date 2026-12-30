"""Run four local validators while the caller holds the network directory lock."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus.genesis import load_genesis
from agency.lab.comet_agency_net import (
    AGENCY_GENESIS_NAME,
    AgencyNetRunner,
    agency_genesis_payload,
    agency_members,
    issuer_key_text,
)
from agency.lab.comet_smoke import (
    VALIDATOR_COUNT,
    LabError,
    load_toml,
    prepare_output_dir,
    stop_all,
    validate_binary_arg,
    validate_whole_timeout,
)
from agency.peers.identities import PeerIdentity, PeerPublicKey


def read_identity(home: Path) -> PeerIdentity:
    raw = base64.b64decode((home / "agency/issuer.key").read_bytes().strip(), validate=True)
    return PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))


def _public_identities(runner: AgencyNetRunner, create: bool) -> list[PeerPublicKey]:
    """Each child handles one application key. Only its fingerprint crosses the pipe."""

    def fetch(index: int) -> PeerPublicKey:
        home = runner.output / f"node{index}"
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agency.lab.local_network",
                    "create" if create else "check",
                    str(home),
                ],
                check=True,
                capture_output=True,
                timeout=runner.deadline.bound(60),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LabError(f"node{index}: validator key initialization failed") from exc
        return PeerPublicKey.from_fingerprint(result.stdout.decode("ascii").strip())

    with ThreadPoolExecutor(max_workers=VALIDATOR_COUNT) as pool:
        return list(pool.map(fetch, range(VALIDATOR_COUNT)))


def _check_homes(runner: AgencyNetRunner) -> None:
    # CometBFT and the ABCI hosts can silently initialize missing files on startup.
    for index in range(VALIDATOR_COUNT):
        home = runner.output / f"node{index}"
        for name in (
            "config/config.toml",
            "config/genesis.json",
            "config/node_key.json",
            "config/priv_validator_key.json",
            "data/priv_validator_state.json",
            "data/blockstore.db/CURRENT",
            "data/cs.wal/wal",
            "data/evidence.db/CURRENT",
            "data/state.db/CURRENT",
            "data/tx_index.db/CURRENT",
            "agency/issuer.key",
            "agency/peer.log",
        ):
            if not (home / name).is_file():
                raise LabError(f"missing validator state: {home / name}")
        config = load_toml(home / "config/config.toml")
        if config.get("priv_validator_laddr") or config["rpc"].get("grpc_laddr"):
            raise LabError("unexpected additional validator listener")


def _initialize(runner: AgencyNetRunner, *, create: bool, public_only: bool) -> None:
    if create and not public_only:
        runner.phase_identity()
        return
    if not create:
        _check_homes(runner)
    if public_only:
        public = _public_identities(runner, create)
    else:
        runner.identities = [
            read_identity(runner.output / f"node{i}") for i in range(VALIDATOR_COUNT)
        ]
        public = [identity.public for identity in runner.identities]
    runner.genesis_path = runner.output / AGENCY_GENESIS_NAME
    expected = agency_genesis_payload(agency_members(public))
    if create:
        with runner.genesis_path.open("x", encoding="utf-8") as file:
            json.dump(expected, file, indent=2)
    runner.membership = load_genesis(runner.genesis_path)
    if json.loads(runner.genesis_path.read_bytes()) != expected:
        raise LabError("validator keys do not match Agency genesis")
    if not create:
        runner.configure_homes()
    for node, key in zip(runner.nodes, public, strict=True):
        node.peer_id = key.peer_id


@contextmanager
def local_network(
    binary: Path, root: Path, *, create: bool, timeout: float = 600.0, public_only: bool = False
) -> Iterator[AgencyNetRunner]:
    """Create or reopen one loopback network, retaining its state on exit."""
    runner = AgencyNetRunner(
        validate_binary_arg(str(binary)), root, validate_whole_timeout(timeout)
    )
    runner.phase_version()
    if create:
        prepare_output_dir(str(root))
        runner.phase_testnet()
    _initialize(runner, create=create, public_only=public_only)
    try:
        runner.phase_start4()
        yield runner
    finally:
        cleanup = stop_all([*runner.processes.values(), *runner.hosts.values()])
        if cleanup["errors"] or not cleanup["confirmed_stopped"]:
            raise LabError(f"local network cleanup failed: {cleanup['errors']}")


if __name__ == "__main__":
    home = Path(sys.argv[2])
    if sys.argv[1] == "create":
        key = home / "agency/issuer.key"
        key.parent.mkdir(mode=0o700)
        with key.open("x", encoding="ascii") as file:
            file.write(issuer_key_text(PeerIdentity.generate()) + "\n")
    print(read_identity(home).fingerprint)
