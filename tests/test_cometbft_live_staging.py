"""Hermetic tests for scripts/local_cometbft_staging.py (single-host staging).

No cometbft binary is launched by the default suite: the digest/version gate,
strict genesis generation, loopback peer wiring, app-hash decoding, replay
oracle and report discipline are exercised with local fixtures. The real
4-process run is gated behind AGENCY_LIVE_STAGING=1 plus a pinned binary and
its expected SHA-256.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agency.lab.comet_smoke import (
    CommandResult,
    LabError,
    LabHooks,
    NodeSpec,
)
from agency.peers.canonical import digest_json
from agency.peers.genesis import genesis_payload, load_pinned_genesis
from agency.peers.identities import PeerIdentity

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "local_cometbft_staging.py"
LIVE_BINARY = os.environ.get("AGENCY_LIVE_COMETBFT", "")
LIVE_DIGEST = os.environ.get("AGENCY_LIVE_COMETBFT_SHA256", "")


def _load_script():
    spec = importlib.util.spec_from_file_location("local_cometbft_staging", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="script")
def script_fixture():
    return _load_script()


def _identities(count: int = 4) -> list[PeerIdentity]:
    return [PeerIdentity.from_private_key(Ed25519PrivateKey.generate()) for _ in range(count)]


def _hooks_with_version(version: str = "0.38.26") -> LabHooks:
    hooks = LabHooks()
    hooks.run = lambda _argv, _timeout: CommandResult(0, version + "\n", "")  # type: ignore[assignment]
    return hooks


# --- binary / digest gate ------------------------------------------------------


def test_missing_binary_refused(script, tmp_path: Path) -> None:
    with pytest.raises(LabError, match="does not exist"):
        script.verify_binary(tmp_path / "cometbft", "0" * 64)


def test_mismatched_digest_refused(script, tmp_path: Path) -> None:
    binary = tmp_path / "cometbft"
    binary.write_bytes(b"fixture")
    with pytest.raises(LabError, match="digest mismatch"):
        script.verify_binary(binary, hashlib.sha256(b"other").hexdigest())


def test_malformed_expected_digest_refused(script, tmp_path: Path) -> None:
    binary = tmp_path / "cometbft"
    binary.write_bytes(b"fixture")
    with pytest.raises(LabError, match="64 hexadecimal"):
        script.verify_binary(binary, "not-a-digest")


def test_verify_accepts_pinned_version_and_digest(script, tmp_path: Path) -> None:
    payload = b"pinned-binary-fixture"
    binary = tmp_path / "cometbft"
    binary.write_bytes(payload)
    info = script.verify_binary(binary, hashlib.sha256(payload).hexdigest(), _hooks_with_version())
    assert info["version"] == script.EXPECTED_VERSION == "0.38.26"
    assert info["matches"] is True
    assert info["sha256"] == hashlib.sha256(payload).hexdigest()


def test_wrong_version_is_refused_even_with_matching_digest(script, tmp_path: Path) -> None:
    payload = b"pinned-binary-fixture"
    binary = tmp_path / "cometbft"
    binary.write_bytes(payload)
    with pytest.raises(LabError, match="version"):
        script.verify_binary(
            binary,
            hashlib.sha256(payload).hexdigest(),
            _hooks_with_version("0.38.25"),
        )


# --- strict genesis ------------------------------------------------------------


def test_strict_genesis_has_four_distinct_ed25519_keys_and_equal_power(
    script, tmp_path: Path
) -> None:
    identities = _identities()
    document = script.genesis_document(identities)
    path = tmp_path / script.GENESIS_NAME
    path.write_text(json.dumps(document), encoding="utf-8")
    genesis = load_pinned_genesis(path)

    assert len(genesis.validators) == 4
    assert len({validator.public.fingerprint for validator in genesis.validators}) == 4
    assert len({validator.voting_power for validator in genesis.validators}) == 1
    assert all(validator.voting_power == script.POWER for validator in genesis.validators)
    assert genesis.digest == document["digest"]
    assert [validator.public.fingerprint for validator in genesis.validators] == [
        identity.fingerprint for identity in identities
    ]
    assert genesis.membership.root


def test_genesis_document_digest_matches_canonical_payload(script) -> None:
    identities = _identities()
    document = script.genesis_document(identities)
    payload = genesis_payload(
        chain_id=script.CHAIN_ID,
        policy_version=script.POLICY_VERSION,
        validators=[
            {"public_key": identity.fingerprint, "voting_power": script.POWER}
            for identity in identities
        ],
    )
    assert document["digest"] == digest_json(payload)
    assert set(document) == {"chain_id", "policy_version", "validators", "digest"}


# --- loopback wiring -----------------------------------------------------------


def test_persistent_peers_are_loopback_and_exclude_self(script) -> None:
    nodes = [
        NodeSpec(
            index=i,
            node_id=f"{i:040x}",
            home=Path(f"node{i}"),
            p2p_port=26656 + i,
            rpc_port=26676 + i,
        )
        for i in range(4)
    ]
    for node in nodes:
        peers = script.persistent_peers(nodes, node.index)
        assert peers.count(",") == 2
        assert node.node_id not in peers
        assert "127.0.0.1" in peers
        assert "0.0.0.0" not in peers


def test_node_argv_points_at_own_abci_host_and_loopback(script) -> None:
    node = NodeSpec(index=0, node_id="a" * 40, home=Path("node0"), p2p_port=27000, rpc_port=27001)
    argv = script.node_argv(Path("cometbft"), node, "peer@127.0.0.1:27002", abci_port=27003)
    assert argv[0] == "cometbft"
    assert "tcp://127.0.0.1:27003" in argv
    assert "tcp://127.0.0.1:27000" in argv
    assert "tcp://127.0.0.1:27001" in argv
    assert "peer@127.0.0.1:27002" in argv


# --- app hash / replay oracle --------------------------------------------------


def test_decode_app_hash_restores_ascii_hex_digest(script) -> None:
    digest = "ab" * 32
    # CometBFT HexBytes on the wire: hex of the ASCII-encoded app digest.
    assert script.decode_app_hash(digest.encode("ascii").hex()) == digest
    assert script.decode_app_hash(digest) == digest


def test_bft_time_ms_matches_host_conversion(script) -> None:
    assert script.bft_time_ms("2026-11-21T21:57:18.7376175Z") == 1795298238737
    assert script.bft_time_ms("2026-11-21T21:57:18Z") == 1795298238000


def test_replay_app_hash_is_deterministic(script) -> None:
    identities = _identities()
    document = script.genesis_document(identities)
    # Build the membership through the production loader via a temp document.
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
        json.dump(document, handle)
        name = handle.name
    try:
        genesis = load_pinned_genesis(name)
        blocks = [
            (1, "agency-staging", 1000, []),
            (2, "agency-staging", 2000, []),
            (3, "agency-staging", 3000, []),
        ]
        first = script.replay_chain(genesis.membership, blocks)
        second = script.replay_chain(genesis.membership, blocks)
        assert first[0] == second[0]
        assert len(first[0]) == 64
    finally:
        Path(name).unlink(missing_ok=True)


# --- report discipline ---------------------------------------------------------


def test_minimal_pass_report_is_valid_and_sanitized(script, tmp_path: Path) -> None:
    report: dict[str, Any] = {
        "schema": script.SCHEMA,
        "label": script.LABEL,
        "status": "PASS",
        "failures": [],
        "staging_only": True,
        "live_transport": True,
        "not_proved": list(script.NOT_PROVED),
        "binary": {"path": "cometbft", "sha256": "a" * 64, "version": "0.38.26"},
        "cleanup": {"confirmed_stopped": True, "errors": []},
        "phases": [
            {"name": name, "status": "passed", "detail": "ok", "duration_s": 0.0}
            for name in script.PHASE_SEQUENCE
        ],
        "replay": [{"node": f"node{index}", "match": True} for index in range(4)],
    }
    script.validate_report(report)
    script.assert_sanitized(json.dumps(report))


def test_fail_report_without_failures_is_refused(script) -> None:
    report = {
        "schema": script.SCHEMA,
        "label": script.LABEL,
        "status": "FAIL",
        "failures": [],
        "phases": [],
    }
    with pytest.raises(LabError):
        script.validate_report(report)


def test_sanitization_refuses_private_key_markers(script) -> None:
    with pytest.raises(LabError):
        script.assert_sanitized(json.dumps({"note": "see priv_validator_key.json"}))


# --- live scenario (gated) -----------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("AGENCY_LIVE_STAGING") != "1",
    reason="set AGENCY_LIVE_STAGING=1 to run the live single-host staging",
)
@pytest.mark.skipif(
    not LIVE_BINARY or not Path(LIVE_BINARY).is_file(),
    reason="set AGENCY_LIVE_COMETBFT to the pinned cometbft binary path",
)
@pytest.mark.skipif(not LIVE_DIGEST, reason="set AGENCY_LIVE_COMETBFT_SHA256 to the pinned digest")
def test_live_single_host_staging(tmp_path: Path) -> None:
    script = _load_script()
    output = tmp_path / "staging"
    output.mkdir()
    report = script.run_staging(Path(LIVE_BINARY), LIVE_DIGEST, output, 300.0)
    assert report["status"] == "PASS", report["failures"]
    assert report["cleanup"]["confirmed_stopped"] is True
    assert report["heights"]["min_committed"] >= 3
