"""Local four-process CometBFT staging preparation tests.

No CometBFT binary is launched and no network call is made: the digest gate,
config generation and loopback ABCI wiring are exercised with local fixtures.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.consensus import local_staging
from agency.consensus.abci.host import ABCIHost
from agency.consensus.app_state import BlockContext
from agency.consensus.local_staging import (
    LABEL,
    NOT_PROVED,
    StagingConfig,
    StagingError,
    build_abci_hosts,
    build_staging_config,
    make_application,
    start_abci_hosts,
    validate_binary,
)
from agency.peers.canonical import digest_json
from agency.peers.genesis import VALIDATOR_COUNT, genesis_payload
from agency.peers.identities import PeerIdentity

CHAIN_ID = "agency-staging-1"
POLICY_VERSION = "peer-policy/1"
POWER = 7
NODE_IDS = tuple(f"{i:040x}" for i in range(1, VALIDATOR_COUNT + 1))
P2P_PORTS = tuple(26656 + i for i in range(VALIDATOR_COUNT))
RPC_PORTS = tuple(26676 + i for i in range(VALIDATOR_COUNT))
ABCI_PORTS = tuple(26686 + i for i in range(VALIDATOR_COUNT))


def _identities(count: int = VALIDATOR_COUNT) -> list[PeerIdentity]:
    return [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(count)]


def _document(identities: list[PeerIdentity] | None = None) -> dict[str, Any]:
    keys = identities if identities is not None else _identities()
    payload = genesis_payload(
        chain_id=CHAIN_ID,
        policy_version=POLICY_VERSION,
        validators=[
            {"public_key": identity.fingerprint, "voting_power": POWER} for identity in keys
        ],
    )
    return {**payload, "digest": digest_json(payload)}


def _write_document(tmp_path: Path, document: dict[str, Any]) -> Path:
    path = tmp_path / "genesis.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _binary(tmp_path: Path, content: bytes = b"cometbft-staging-fixture") -> tuple[Path, str]:
    path = tmp_path / "cometbft"
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def _homes(tmp_path: Path, count: int = VALIDATOR_COUNT) -> list[Path]:
    homes: list[Path] = []
    for index in range(count):
        home = tmp_path / f"node{index}"
        home.mkdir()
        homes.append(home)
    return homes


def _config(
    tmp_path: Path,
    *,
    document: dict[str, Any] | None = None,
    abci_ports: tuple[int, ...] = ABCI_PORTS,
) -> StagingConfig:
    genesis_path = _write_document(tmp_path, document if document is not None else _document())
    binary, digest = _binary(tmp_path)
    return build_staging_config(
        genesis_path=genesis_path,
        homes=_homes(tmp_path),
        node_ids=NODE_IDS,
        p2p_ports=P2P_PORTS,
        rpc_ports=RPC_PORTS,
        abci_ports=abci_ports,
        binary=binary,
        binary_sha256=digest,
    )


def test_config_generation_builds_four_loopback_nodes_and_persistent_peers(tmp_path: Path) -> None:
    config = _config(tmp_path)

    assert len(config.nodes) == VALIDATOR_COUNT
    assert [node.index for node in config.nodes] == list(range(VALIDATOR_COUNT))
    assert [node.node_id for node in config.nodes] == list(NODE_IDS)
    assert len({node.home.resolve() for node in config.nodes}) == VALIDATOR_COUNT
    assert config.chain_id == CHAIN_ID

    for node in config.nodes:
        assert node.p2p_laddr == f"tcp://127.0.0.1:{node.p2p_port}"
        assert node.rpc_laddr == f"tcp://127.0.0.1:{node.rpc_port}"
        assert node.abci_laddr == f"tcp://127.0.0.1:{node.abci_port}"
        expected = ",".join(
            f"{other.node_id}@127.0.0.1:{other.p2p_port}"
            for other in config.nodes
            if other.index != node.index
        )
        assert config.persistent_peers(node.index) == expected
        assert len(expected.split(",")) == VALIDATOR_COUNT - 1
        assert node.node_id not in expected
        assert "0.0.0.0" not in expected


def test_config_generation_pins_strict_genesis_digest_and_membership(tmp_path: Path) -> None:
    document = _document()
    config = _config(tmp_path, document=document)

    assert config.genesis_digest == document["digest"]
    assert config.genesis_digest == digest_json(
        genesis_payload(
            chain_id=document["chain_id"],
            policy_version=document["policy_version"],
            validators=document["validators"],
        )
    )
    assert config.membership_root == config.genesis.membership.root
    assert [v.public.fingerprint for v in config.genesis.validators] == [
        validator["public_key"] for validator in document["validators"]
    ]
    report = config.to_report()
    assert report["genesis_digest"] == config.genesis_digest
    assert report["membership_root"] == config.membership_root


@pytest.mark.parametrize("mode", ["bad_digest", "three_validators", "duplicate_key"])
def test_strict_genesis_failure_refused(tmp_path: Path, mode: str) -> None:
    keys = _identities()
    if mode == "duplicate_key":
        keys[-1] = keys[0]
    if mode == "three_validators":
        keys = keys[:3]
    document = _document(keys)
    if mode == "bad_digest":
        document["digest"] = "0" * 64

    genesis_path = _write_document(tmp_path, document)
    binary, digest = _binary(tmp_path)
    with pytest.raises(StagingError, match="genesis"):
        build_staging_config(
            genesis_path=genesis_path,
            homes=_homes(tmp_path),
            node_ids=NODE_IDS,
            p2p_ports=P2P_PORTS,
            rpc_ports=RPC_PORTS,
            abci_ports=ABCI_PORTS,
            binary=binary,
            binary_sha256=digest,
        )


@pytest.mark.parametrize("count", [3, VALIDATOR_COUNT])
def test_node_homes_must_be_four_distinct_directories(tmp_path: Path, count: int) -> None:
    genesis_path = _write_document(tmp_path, _document())
    binary, digest = _binary(tmp_path)
    homes = _homes(tmp_path, count)
    if count == VALIDATOR_COUNT:
        homes[-1] = homes[0]

    with pytest.raises(StagingError, match="node home"):
        build_staging_config(
            genesis_path=genesis_path,
            homes=homes,
            node_ids=NODE_IDS,
            p2p_ports=P2P_PORTS,
            rpc_ports=RPC_PORTS,
            abci_ports=ABCI_PORTS,
            binary=binary,
            binary_sha256=digest,
        )


def test_missing_binary_refused_with_clear_error(tmp_path: Path) -> None:
    absent = tmp_path / "cometbft"
    with pytest.raises(StagingError, match="absent"):
        validate_binary(absent, "0" * 64)


def test_mismatched_binary_digest_refused_with_clear_error(tmp_path: Path) -> None:
    binary, _digest = _binary(tmp_path)
    with pytest.raises(StagingError, match="digest mismatch"):
        validate_binary(binary, "f" * 64)


def test_no_fabricated_keys_in_config_or_report(tmp_path: Path) -> None:
    document = _document()
    config = _config(tmp_path, document=document)

    report_text = json.dumps(config.to_report())
    for marker in ("PRIVATE KEY", "priv_validator_key", "node_key", "issuer.key"):
        assert marker not in report_text
    assert not any("private" in key.lower() for key in config.to_report())
    assert json.loads(report_text)["nodes"][0]["node_id"] == NODE_IDS[0]
    assert [validator.public.fingerprint for validator in config.genesis.validators] == [
        validator["public_key"] for validator in document["validators"]
    ]


def test_no_fabricated_quorum_or_finality_and_honest_caveats(tmp_path: Path) -> None:
    config = _config(tmp_path)

    assert config.label == LABEL == "single-host-staging"
    assert config.staging_only is True
    for caveat in (
        "single-host-staging-only",
        "no-real-peer-authority",
        "no-quorum-proof",
        "no-finality-proof",
    ):
        assert caveat in NOT_PROVED
        assert caveat in config.not_proved
    report = config.to_report()
    assert report["label"] == LABEL
    assert report["staging_only"] is True
    assert set(NOT_PROVED) <= set(report["not_proved"])
    assert "quorum" not in report
    assert "finality" not in report


def test_deterministic_app_is_derived_only_from_pinned_genesis(tmp_path: Path) -> None:
    config = _config(tmp_path)
    membership = config.genesis.membership
    ctx = BlockContext(
        height=1,
        chain_id=CHAIN_ID,
        bft_time_ms=1000,
        membership_epoch=membership.epoch,
        membership_root=membership.root,
    )

    outcomes = []
    for _ in range(2):
        app = make_application(config)
        result = app.finalize_block([], ctx)
        app.commit()
        outcomes.append((result.app_hash, app.info().last_block_app_hash))

    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] == outcomes[0][1]


def test_abci_hosts_are_built_and_started_on_loopback(tmp_path: Path) -> None:
    config = _config(tmp_path, abci_ports=(0, 0, 0, 0))

    built = build_abci_hosts(config)
    assert len(built) == VALIDATOR_COUNT
    assert all(isinstance(host, ABCIHost) for host in built)

    started = start_abci_hosts(config)
    try:
        assert len(started) == VALIDATOR_COUNT
        assert all(host.port > 0 for host in started)
    finally:
        for host in started:
            host.stop()


def test_module_imports_no_lab_or_key_generation() -> None:
    source = Path(local_staging.__file__).read_text(encoding="utf-8")
    assert "PeerIdentity.generate" not in source
    assert "Ed25519PrivateKey.generate" not in source
    assert "agency.lab" not in source
