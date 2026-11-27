"""Prepare a portable multi-host launch contract without resilience or deployment claims.

This module validates an owner-supplied description of independent hosts and
plans launch argv for one target host. It never contacts a network, imports a
process launcher, generates keys, or executes a command. A validated config is
a plan input only: no independent-host, quorum or finality proof exists here.
"""

from __future__ import annotations

import ipaddress
import posixpath
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Final, NoReturn

from agency.peers.canonical import (
    SchemaError,
    validate_digest,
    validate_integer,
    validate_peer_id,
    validate_string,
)

SCHEMA: Final = "agency.consensus.multi_host_contract/v1"
NOT_PROVED: Final[tuple[str, ...]] = (
    "independent-host-resilience",
    "byzantine-fault-tolerance",
    "quorum-proof",
    "finality-proof",
    "host-independent-authority",
    "transport-deployment",
    "production-readiness",
)
EXECUTION_REFUSED: Final = (
    "multi-host launch execution is refused: plan-only slice, no launch command is run"
)
MIN_CLOCK_SKEW_SECONDS: Final = 1
MAX_CLOCK_SKEW_SECONDS: Final = 300
MIN_PEERS: Final = 2
_LAUNCHER: Final = "agency-multi-host-launch"


class MultiHostContractError(ValueError):
    """Contract inputs are ambiguous, absent or would imply deployed authority."""


class ExecutionRefused(MultiHostContractError):
    """Every launch is refused in this plan-only slice."""


@dataclass(frozen=True, slots=True)
class AdvertisedAddress:
    """A syntactic IP-literal listen address; loopback status is derived, not claimed."""

    host: str
    port: int
    loopback: bool

    @classmethod
    def parse(cls, value: str) -> AdvertisedAddress:
        if not isinstance(value, str):
            raise MultiHostContractError("advertised address must be a string")
        raw = value.strip()
        raw = raw.removeprefix("tcp://")
        if raw.startswith("["):
            host, separator, tail = raw[1:].partition("]")
            if not separator or not tail.startswith(":"):
                raise MultiHostContractError("invalid advertised address")
            port_text = tail[1:]
        else:
            host, separator, port_text = raw.rpartition(":")
            if not separator:
                raise MultiHostContractError("invalid advertised address")
        host = host.strip()
        if not host:
            raise MultiHostContractError("invalid advertised address host")
        try:
            port = int(port_text)
        except ValueError as exc:
            raise MultiHostContractError("invalid advertised address port") from exc
        if not 1 <= port <= 65535:
            raise MultiHostContractError("advertised address port out of range")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise MultiHostContractError("advertised address must be an IP literal") from exc
        if ip.is_unspecified or ip.is_multicast:
            raise MultiHostContractError("advertised address must not be unspecified or multicast")
        normalized = f"[{ip}]" if ip.version == 6 else str(ip)
        return cls(host=normalized, port=port, loopback=ip.is_loopback)

    def as_laddr(self) -> str:
        return f"tcp://{self.host}:{self.port}"


@dataclass(frozen=True, slots=True)
class PeerInput:
    """Untrusted host description: peer id, address string and two absolute paths."""

    peer_id: str
    address: str
    key_path: str
    store_path: str


@dataclass(frozen=True, slots=True)
class PeerSpec:
    """One validated host: one peer id, one address, one key path, one store path."""

    peer_id: str
    address: AdvertisedAddress
    key_path: str
    store_path: str


@dataclass(frozen=True, slots=True)
class MultiHostConfig:
    """A validated, plan-only description of independent hosts."""

    schema: str
    label: str
    chain_id: str
    genesis_digest: str
    transport_auth_required: bool
    max_clock_skew_seconds: int
    peers: tuple[PeerSpec, ...]
    not_proved: tuple[str, ...]
    plan_only: bool

    def to_report(self) -> dict[str, Any]:
        """A sanitized projection: no key material, no proof, no execution claim."""
        return {
            "schema": self.schema,
            "label": self.label,
            "chain_id": self.chain_id,
            "genesis_digest": self.genesis_digest,
            "transport_auth_required": self.transport_auth_required,
            "max_clock_skew_seconds": self.max_clock_skew_seconds,
            "peers": [
                {
                    "peer_id": peer.peer_id,
                    "address": peer.address.as_laddr(),
                    "loopback": peer.address.loopback,
                    "key_path": peer.key_path,
                    "store_path": peer.store_path,
                }
                for peer in self.peers
            ],
            "not_proved": list(self.not_proved),
            "plan_only": self.plan_only,
        }


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    """Deterministic argv for one target host; never an executed process."""

    peer_id: str
    argv: tuple[str, ...]
    not_proved: tuple[str, ...]
    plan_only: bool

    def command(self) -> str:
        return shlex.join(self.argv)


def _fail(message: str) -> NoReturn:
    raise MultiHostContractError(message)


def _string(value: Any, field: str, maximum: int) -> str:
    try:
        return validate_string(value, field, minimum=1, maximum=maximum)
    except SchemaError as exc:
        raise MultiHostContractError(str(exc)) from exc


def _digest(value: Any) -> str:
    try:
        return validate_digest(value, "genesis digest")
    except SchemaError as exc:
        raise MultiHostContractError(str(exc)) from exc


def _peer_id(value: Any) -> str:
    try:
        return validate_peer_id(value, "peer id")
    except SchemaError as exc:
        raise MultiHostContractError(str(exc)) from exc


def _clock_skew(value: Any) -> int:
    try:
        return validate_integer(
            value, MIN_CLOCK_SKEW_SECONDS, MAX_CLOCK_SKEW_SECONDS, "clock skew seconds"
        )
    except SchemaError as exc:
        raise MultiHostContractError(str(exc)) from exc


def _path(value: Any) -> str:
    if not isinstance(value, str):
        _fail("path must be a string")
    normalized = value.strip()
    if not (PurePosixPath(normalized).is_absolute() or PureWindowsPath(normalized).is_absolute()):
        _fail(f"path must be absolute: {value!r}")
    return normalized


def _path_key(value: str) -> str:
    return posixpath.normpath(value.replace("\\", "/")).lower()


def build_config(
    *,
    label: str,
    chain_id: str,
    genesis_digest: str,
    transport_auth_required: bool,
    max_clock_skew_seconds: int,
    peers: Sequence[PeerInput],
) -> MultiHostConfig:
    """Validate every boundary, then build the plan-only multi-host contract."""
    checked_label = _string(label, "label", 128)
    checked_chain_id = _string(chain_id, "chain_id", 64)
    checked_digest = _digest(genesis_digest)
    if transport_auth_required is not True:
        _fail("transport authentication is required")
    checked_skew = _clock_skew(max_clock_skew_seconds)
    if isinstance(peers, (str, bytes, Mapping)) or not isinstance(peers, Sequence):
        _fail("peers must be a sequence")
    if len(peers) < MIN_PEERS:
        _fail(f"a multi-host contract needs at least {MIN_PEERS} peers")

    specs: list[PeerSpec] = []
    seen_ids: set[str] = set()
    seen_addresses: set[str] = set()
    key_paths: dict[str, str] = {}
    store_paths: dict[str, str] = {}
    for index, raw in enumerate(peers):
        if not isinstance(raw, PeerInput):
            _fail(f"peers[{index}] must be a PeerInput")
        peer_id = _peer_id(raw.peer_id)
        if peer_id in seen_ids:
            _fail(f"duplicate peer id: {peer_id}")
        seen_ids.add(peer_id)
        address = AdvertisedAddress.parse(raw.address)
        advertised = address.as_laddr()
        if advertised in seen_addresses:
            _fail(f"duplicate advertised address: {advertised}")
        seen_addresses.add(advertised)
        key_path = _path(raw.key_path)
        store_path = _path(raw.store_path)
        key_key = _path_key(key_path)
        store_key = _path_key(store_path)
        if key_key in key_paths:
            _fail(f"duplicate key path shared by peers: {key_path}")
        if store_key in store_paths:
            _fail(f"duplicate store path shared by peers: {store_path}")
        key_paths[key_key] = peer_id
        store_paths[store_key] = peer_id
        specs.append(
            PeerSpec(peer_id=peer_id, address=address, key_path=key_path, store_path=store_path)
        )
    if set(key_paths) & set(store_paths):
        _fail("key and store paths must not be shared")

    return MultiHostConfig(
        schema=SCHEMA,
        label=checked_label,
        chain_id=checked_chain_id,
        genesis_digest=checked_digest,
        transport_auth_required=True,
        max_clock_skew_seconds=checked_skew,
        peers=tuple(specs),
        not_proved=NOT_PROVED,
        plan_only=True,
    )


def plan_launch(config: MultiHostConfig, target_peer_id: str) -> LaunchPlan:
    """Emit deterministic argv for one target host; the other hosts are peers only."""
    target = next((peer for peer in config.peers if peer.peer_id == target_peer_id), None)
    if target is None:
        _fail(f"unknown target peer: {target_peer_id}")
    others = sorted(
        (peer for peer in config.peers if peer.peer_id != target_peer_id),
        key=lambda peer: peer.peer_id,
    )
    persistent_peers = ",".join(f"{peer.peer_id}@{peer.address.as_laddr()}" for peer in others)
    argv = (
        _LAUNCHER,
        "--peer-id",
        target.peer_id,
        "--address",
        target.address.as_laddr(),
        "--key-path",
        target.key_path,
        "--store-path",
        target.store_path,
        "--genesis-digest",
        config.genesis_digest,
        "--transport-auth",
        "required",
        "--max-clock-skew-seconds",
        str(config.max_clock_skew_seconds),
        "--persistent-peers",
        persistent_peers,
    )
    return LaunchPlan(
        peer_id=target.peer_id,
        argv=argv,
        not_proved=config.not_proved,
        plan_only=True,
    )


def execute_launch(config: MultiHostConfig, target_peer_id: str) -> NoReturn:
    """Refuse every launch in this slice; no process, socket or command is used."""
    raise ExecutionRefused(EXECUTION_REFUSED)
