"""Prepare a four-process single-host CometBFT staging without authority claims.

Inputs are an owner-provided strict genesis, caller-supplied node IDs/homes and
a digest-pinned cometbft binary. Nothing here generates signing keys, contacts
a network, or claims quorum or finality: every artefact is labelled staging.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from agency.consensus.abci.host import ABCIHost
from agency.consensus.app import AgencyApplication
from agency.peers.genesis import Genesis, GenesisError, load_pinned_genesis

SCHEMA: Final = "agency.consensus.local_staging/v1"
LABEL: Final = "single-host-staging"
VALIDATOR_COUNT: Final = 4
_LOOPBACK: Final = "127.0.0.1"
_HEX_DIGITS: Final = frozenset("0123456789abcdef")
NOT_PROVED: Final = (
    "single-host-staging-only",
    "independent-host-resilience",
    "byzantine-fault-tolerance",
    "no-real-peer-authority",
    "no-quorum-proof",
    "no-finality-proof",
    "production-readiness",
)


class StagingError(ValueError):
    """Staging inputs are absent, invalid, or would fabricate authority."""


@dataclass(frozen=True, slots=True)
class NodeSpec:
    """One staged validator: a distinct home and caller-supplied loopback ports."""

    index: int
    node_id: str
    home: Path
    p2p_port: int
    rpc_port: int
    abci_port: int

    @property
    def p2p_laddr(self) -> str:
        return f"tcp://{_LOOPBACK}:{self.p2p_port}"

    @property
    def rpc_laddr(self) -> str:
        return f"tcp://{_LOOPBACK}:{self.rpc_port}"

    @property
    def abci_laddr(self) -> str:
        return f"tcp://{_LOOPBACK}:{self.abci_port}"


@dataclass(frozen=True, slots=True)
class StagingConfig:
    """The validated, honest description of a single-host staging run."""

    label: str
    chain_id: str
    genesis_digest: str
    membership_root: str
    binary: Path
    binary_sha256: str
    genesis: Genesis
    nodes: tuple[NodeSpec, ...]
    not_proved: tuple[str, ...]
    staging_only: bool

    def persistent_peers(self, index: int) -> str:
        """Loopback ``ID@host:port`` peers for one node, excluding itself."""
        return ",".join(
            f"{node.node_id}@{_LOOPBACK}:{node.p2p_port}"
            for node in self.nodes
            if node.index != index
        )

    def to_report(self) -> dict[str, Any]:
        """A sanitized projection: no key material and no authority claim."""
        return {
            "schema": SCHEMA,
            "label": self.label,
            "staging_only": self.staging_only,
            "chain_id": self.chain_id,
            "genesis_digest": self.genesis_digest,
            "membership_root": self.membership_root,
            "binary": {"path": str(self.binary), "sha256": self.binary_sha256},
            "not_proved": list(self.not_proved),
            "nodes": [
                {
                    "index": node.index,
                    "node_id": node.node_id,
                    "home": str(node.home),
                    "p2p_laddr": node.p2p_laddr,
                    "rpc_laddr": node.rpc_laddr,
                    "abci_laddr": node.abci_laddr,
                }
                for node in self.nodes
            ],
            "persistent_peers": {
                f"node{node.index}": self.persistent_peers(node.index) for node in self.nodes
            },
        }


def _check_count(name: str, values: Sequence[Any]) -> None:
    if len(values) != VALIDATOR_COUNT:
        raise StagingError(f"staging requires exactly {VALIDATOR_COUNT} {name}, got {len(values)}")


def validate_binary(binary: Path, expected_sha256: str) -> str:
    """Return the verified SHA-256 of an existing, digest-pinned cometbft binary."""
    path = Path(binary)
    if not path.is_absolute():
        raise StagingError(f"cometbft binary must be an absolute path: {binary!s}")
    if not path.is_file():
        raise StagingError(f"cometbft binary is absent: {path}")
    expected = expected_sha256.strip().lower()
    if len(expected) != 64 or any(char not in _HEX_DIGITS for char in expected):
        raise StagingError("expected cometbft binary digest must be 64 hexadecimal characters")
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            hasher.update(chunk)
    actual = hasher.hexdigest()
    if actual != expected:
        raise StagingError(f"cometbft binary digest mismatch: expected {expected}, found {actual}")
    return actual


def build_staging_config(
    *,
    genesis_path: Path,
    homes: Sequence[Path],
    node_ids: Sequence[str],
    p2p_ports: Sequence[int],
    rpc_ports: Sequence[int],
    abci_ports: Sequence[int],
    binary: Path,
    binary_sha256: str,
) -> StagingConfig:
    """Validate every boundary, then build the loopback staging configuration."""
    digest = validate_binary(binary, binary_sha256)
    try:
        genesis = load_pinned_genesis(genesis_path)
    except GenesisError as exc:
        raise StagingError(f"strict genesis validation failed: {exc}") from exc

    _check_count("node homes", homes)
    _check_count("node ids", node_ids)
    _check_count("p2p ports", p2p_ports)
    _check_count("rpc ports", rpc_ports)
    _check_count("abci ports", abci_ports)
    if len({home.resolve() for home in homes}) != VALIDATOR_COUNT:
        raise StagingError("node homes must be distinct")
    for home in homes:
        if not home.is_dir():
            raise StagingError(f"node home is not a directory: {home}")

    nodes = tuple(
        NodeSpec(
            index=index,
            node_id=node_ids[index],
            home=homes[index],
            p2p_port=p2p_ports[index],
            rpc_port=rpc_ports[index],
            abci_port=abci_ports[index],
        )
        for index in range(VALIDATOR_COUNT)
    )
    return StagingConfig(
        label=LABEL,
        chain_id=genesis.chain_id,
        genesis_digest=genesis.digest,
        membership_root=genesis.membership.root,
        binary=binary,
        binary_sha256=digest,
        genesis=genesis,
        nodes=nodes,
        not_proved=NOT_PROVED,
        staging_only=True,
    )


def make_application(config: StagingConfig) -> AgencyApplication:
    """One fresh deterministic app pinned only to the staged genesis keys."""
    return AgencyApplication(config.genesis.membership)


def build_abci_hosts(config: StagingConfig) -> list[ABCIHost]:
    """One loopback ABCI host per node, each with its own deterministic app."""
    return [
        ABCIHost(make_application(config), host=_LOOPBACK, port=node.abci_port)
        for node in config.nodes
    ]


def start_abci_hosts(config: StagingConfig) -> list[ABCIHost]:
    """Start all hosts; if any bind fails, stop the ones already started."""
    hosts = build_abci_hosts(config)
    started: list[ABCIHost] = []
    try:
        for host in hosts:
            host.start()
            started.append(host)
    except Exception:
        for host in started:
            host.stop()
        raise
    return hosts
