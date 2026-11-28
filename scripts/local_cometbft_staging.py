"""Single-host staging: four real CometBFT 0.38.26 validators + Agency ABCI hosts.

SINGLE-HOST STAGING ONLY. This launches four pinned ``cometbft`` processes on
loopback, each with its own generated validator/node keys and its own
deterministic AgencyApplication host, waits for committed blocks, verifies the
committed app hash against an independent replay of the app, then stops and
confirms every owned process. It is NOT peer authority, quorum proof, finality
proof or a Byzantine/independent-host result.

Modes:

    python scripts/local_cometbft_staging.py --verify \\
        --binary C:/Users/PC/go/bin/cometbft.exe \\
        --digest 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7

    python scripts/local_cometbft_staging.py \\
        --binary C:/Users/PC/go/bin/cometbft.exe \\
        --digest 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7 \\
        --output C:/Users/PC/agency-tools/staging/RUN_ID
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import socket
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from agency.consensus.abci.host import ABCIHost
from agency.consensus.app import AgencyApplication
from agency.lab.comet_agency_net import (
    bft_time_ms_from_header as bft_time_ms,
)
from agency.lab.comet_agency_net import replay_chain
from agency.lab.comet_smoke import (
    EXPECTED_VERSION,
    LabError,
    LabHooks,
    NodeProcess,
    NodeSpec,
    RpcClient,
    RpcError,
    TomlEdit,
    UsageError,
    build_persistent_peers,
    config_edits,
    dig,
    iso_utc,
    poll_until,
    prepare_output_dir,
    rewrite_config,
    run_command,
    show_node_id_argv,
    stop_all,
    testnet_argv,
    validate_binary_arg,
    validate_whole_timeout,
    verify_config,
    version_supported,
)
from agency.peers.canonical import digest_json
from agency.peers.genesis import genesis_payload, load_pinned_genesis
from agency.peers.identities import PeerIdentity

SCHEMA = "agency.consensus.local_cometbft_staging_report/v1"
LABEL = "single-host-staging"
REPORT_NAME = "report.json"
GENESIS_NAME = "agency-genesis.json"
CHAIN_ID = "agency-single-host-staging"
POLICY_VERSION = "peer-policy/1"
POWER = 7
VALIDATOR_COUNT = 4
TARGET_HEIGHT = 3
DEFAULT_WHOLE_TIMEOUT_S = 300.0
_HEX_DIGITS = frozenset("0123456789abcdef")
NOT_PROVED = (
    "single-host-staging-only",
    "independent-host-resilience",
    "byzantine-fault-tolerance",
    "no-real-peer-authority",
    "no-quorum-proof",
    "no-finality-proof",
    "production-readiness",
)
FORBIDDEN_REPORT_MARKERS = (
    "priv_validator_key.json",
    "node_key.json",
    "PRIVATE KEY",
    "issuer.key",
)
PHASE_SEQUENCE = ("version", "genesis", "testnet", "hosts", "start4", "verify_state")


# --- pure helpers --------------------------------------------------------------


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of an existing file."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def verify_binary(
    binary: Path, expected_digest: str, hooks: LabHooks | None = None
) -> dict[str, Any]:
    """Fail closed unless the binary exists, digests exactly and is version-pinned."""
    path = validate_binary_arg(str(binary))
    expected = expected_digest.strip().lower()
    if len(expected) != 64 or any(char not in _HEX_DIGITS for char in expected):
        raise UsageError("expected cometbft binary digest must be 64 hexadecimal characters")
    actual = sha256_file(path)
    if actual != expected:
        raise LabError(f"cometbft binary digest mismatch: expected {expected}, found {actual}")
    hooks = hooks or LabHooks()
    deadline = _deadline(hooks, 30.0)
    result = run_command(hooks, [str(path), "version"], deadline, 30.0)
    version = result.stdout.strip()
    if not version_supported(result.stdout):
        raise LabError(f"cometbft version {version!r} does not match pinned {EXPECTED_VERSION}")
    return {
        "path": str(path),
        "version": version,
        "expected_version": EXPECTED_VERSION,
        "sha256": actual,
        "expected_sha256": expected,
        "matches": True,
    }


def genesis_document(identities: Sequence[PeerIdentity]) -> dict[str, Any]:
    """One strict genesis: four distinct Ed25519 keys, equal voting power."""
    payload = genesis_payload(
        chain_id=CHAIN_ID,
        policy_version=POLICY_VERSION,
        validators=[
            {"public_key": identity.fingerprint, "voting_power": POWER} for identity in identities
        ],
    )
    return {**payload, "digest": digest_json(payload)}


def persistent_peers(nodes: Sequence[NodeSpec], index: int) -> str:
    """Loopback peer list for one node, excluding itself."""
    return build_persistent_peers(nodes, index)


def node_argv(binary: Path, node: NodeSpec, peers: str, *, abci_port: int) -> list[str]:
    """argv for one cometbft validator pointed at its own ABCI host port."""
    return [
        str(binary),
        "start",
        "--home",
        str(node.home),
        "--proxy_app",
        f"tcp://127.0.0.1:{abci_port}",
        "--p2p.laddr",
        node.p2p_laddr,
        "--rpc.laddr",
        node.rpc_laddr,
        "--p2p.persistent_peers",
        peers,
        "--p2p.pex=false",
        "--rpc.unsafe=false",
        "--log_level",
        "error",
    ]


def decode_app_hash(value: str) -> str:
    """CometBFT HexBytes -> the ASCII hex digest the Agency app emitted."""
    try:
        return bytes.fromhex(value).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return value


def assert_sanitized(text: str) -> None:
    """Reject any report text carrying key-file or private key markers."""
    for marker in FORBIDDEN_REPORT_MARKERS:
        if marker in text:
            raise LabError(f"report text contains forbidden marker {marker!r}")


# --- internal helpers ----------------------------------------------------------


def _deadline(hooks: LabHooks, whole_timeout: float):
    from agency.lab.comet_smoke import Deadline

    return Deadline(whole_timeout, clock=hooks.monotonic)


def _start_process(
    hooks: LabHooks, binary: Path, node: NodeSpec, peers: str, output: Path, abci_port: int
) -> NodeProcess:
    handle = (output / f"{node.name}.log").open("ab")
    try:
        proc = hooks.popen(node_argv(binary, node, peers, abci_port=abci_port), handle)
    except Exception:
        handle.close()
        raise
    return NodeProcess(spec=node, proc=proc, handle=handle, log_name=f"{node.name}.log")


def _cometbft_genesis_facts(home: Path) -> dict[str, Any]:
    """Public validator facts from the generated CometBFT genesis (no key bytes)."""
    path = home / "config" / "genesis.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LabError(f"unreadable cometbft genesis {path}: {exc}") from exc
    validators = document.get("validators")
    if not isinstance(validators, list) or len(validators) != VALIDATOR_COUNT:
        raise LabError(f"cometbft genesis must carry exactly {VALIDATOR_COUNT} validators")
    keys: list[str] = []
    powers: list[int] = []
    for validator in validators:
        if not isinstance(validator, dict):
            raise LabError("cometbft genesis validator is not an object")
        key = dig(validator, "pub_key", "value")
        if not isinstance(key, str) or not key:
            raise LabError("cometbft genesis validator has no public key")
        keys.append(key)
        powers.append(int(dig(validator, "power")))
    if len(set(keys)) != VALIDATOR_COUNT:
        raise LabError("cometbft genesis validators must have distinct public keys")
    if len(set(powers)) != 1:
        raise LabError("cometbft genesis validators must have equal power")
    chain_id = str(dig(document, "chain_id"))
    return {
        "chain_id": chain_id,
        "validator_count": len(validators),
        "validator_power": powers[0],
        "distinct_validator_keys": len(set(keys)),
    }


def _wait_abci_ready(hooks: LabHooks, deadline, port: int, what: str) -> None:
    def attempt() -> bool | None:
        try:
            conn = socket.create_connection(("127.0.0.1", port), timeout=0.5)
        except OSError:
            return None
        conn.close()
        return True

    poll_until(hooks, deadline, 40.0, what, attempt, 0.2)


# --- runner --------------------------------------------------------------------


class StagingRunner:
    """Executes the fixed single-host staging with honest, always-cleaned phases."""

    def __init__(
        self,
        binary: Path,
        expected_digest: str,
        output: Path,
        whole_timeout: float,
        hooks: LabHooks | None = None,
    ) -> None:
        self.binary = binary
        self.expected_digest = expected_digest
        self.output = output
        self.hooks = hooks or LabHooks()
        self.deadline = _deadline(self.hooks, whole_timeout)
        self.nodes: list[NodeSpec] = []
        self.abci_ports: list[int] = []
        self.processes: dict[int, NodeProcess] = {}
        self.hosts: list[ABCIHost] = []
        self.rpcs: dict[int, RpcClient] = {}
        self.phases: list[dict[str, Any]] = []
        self.failures: list[str] = []
        self.heights: dict[str, Any] = {}
        self.app_hashes: list[dict[str, Any]] = []
        self.replay: list[dict[str, Any]] = []
        self.queries: list[dict[str, Any]] = []
        self.binary_info: dict[str, Any] = {}
        self.genesis_info: dict[str, Any] = {}
        self.membership: Any = None
        self.genesis_path: Path | None = None
        self.started_utc = ""
        self.finished_utc = ""

    def rpc(self, index: int) -> RpcClient:
        client = self.rpcs.get(index)
        if client is None:
            client = self.hooks.make_rpc(self.nodes[index].rpc_url, self.deadline)
            self.rpcs[index] = client
        return client

    def record(self, name: str, status: str, detail: str, duration_s: float = 0.0) -> None:
        self.phases.append(
            {"name": name, "status": status, "detail": detail, "duration_s": duration_s}
        )

    def phase_version(self) -> None:
        self.binary_info = verify_binary(self.binary, self.expected_digest, self.hooks)

    def phase_genesis(self) -> None:
        identities = [PeerIdentity.generate() for _ in range(VALIDATOR_COUNT)]
        document = genesis_document(identities)
        path = self.output / GENESIS_NAME
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        genesis = load_pinned_genesis(path)
        self.genesis_path = path
        self.membership = genesis.membership
        self.genesis_info = {
            "path": str(path),
            "chain_id": genesis.chain_id,
            "policy_version": genesis.policy_version,
            "genesis_digest": genesis.digest,
            "membership_root": genesis.membership.root,
            "peer_ids": [identity.peer_id for identity in identities],
            "equal_voting_power": POWER,
        }

    def phase_testnet(self) -> None:
        run_command(self.hooks, testnet_argv(self.binary, self.output), self.deadline, 120.0)
        ports = self.hooks.allocate_ports(3 * VALIDATOR_COUNT)
        node_ids: list[str] = []
        for index in range(VALIDATOR_COUNT):
            home = self.output / f"node{index}"
            if not home.is_dir():
                raise LabError(f"testnet did not create node home {home}")
            result = run_command(
                self.hooks, show_node_id_argv(self.binary, home), self.deadline, 30.0
            )
            lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
            node_id = lines[-1] if lines else ""
            if len(node_id) != 40 or any(char not in "0123456789abcdefABCDEF" for char in node_id):
                raise LabError(f"node {index}: unusable node ID {node_id!r}")
            node_ids.append(node_id)
        if len(set(node_ids)) != VALIDATOR_COUNT:
            raise LabError("generated node IDs must be distinct")
        self.nodes = [
            NodeSpec(
                index=index,
                node_id=node_ids[index],
                home=self.output / f"node{index}",
                p2p_port=ports[index],
                rpc_port=ports[VALIDATOR_COUNT + index],
            )
            for index in range(VALIDATOR_COUNT)
        ]
        self.abci_ports = ports[2 * VALIDATOR_COUNT :]
        facts = _cometbft_genesis_facts(self.nodes[0].home)
        self.genesis_info["cometbft"] = facts
        for node in self.nodes:
            config = node.home / "config" / "config.toml"
            if not config.is_file():
                raise LabError(f"missing generated config {config}")
            edits: tuple[TomlEdit, ...] = config_edits(
                node.rpc_port, node.p2p_port, persistent_peers(self.nodes, node.index)
            )
            rewrite_config(config, edits)
            verify_config(config, edits)

    def phase_hosts(self) -> None:
        if self.membership is None:
            raise LabError("membership not initialised; run the genesis phase first")
        hosts = [
            ABCIHost(AgencyApplication(self.membership), host="127.0.0.1", port=abci_port)
            for abci_port in self.abci_ports
        ]
        started: list[ABCIHost] = []
        try:
            for host in hosts:
                host.start()
                started.append(host)
            for index, host in enumerate(started):
                _wait_abci_ready(
                    self.hooks,
                    self.deadline,
                    host.port,
                    f"hosts: host{index} accepting ABCI connections",
                )
        except Exception:
            for host in started:
                host.stop()
            raise
        self.hosts = hosts

    def phase_start4(self) -> None:
        for node in self.nodes:
            self.processes[node.index] = _start_process(
                self.hooks,
                self.binary,
                node,
                persistent_peers(self.nodes, node.index),
                self.output,
                self.abci_ports[node.index],
            )

        def attempt() -> dict[str, int] | None:
            heights: dict[str, int] = {}
            for index in range(VALIDATOR_COUNT):
                height = self.rpc(index).latest_height()
                if height < TARGET_HEIGHT + 1:
                    return None
                heights[f"node{index}"] = height
            return heights

        latest = dict(
            poll_until(
                self.hooks,
                self.deadline,
                90.0,
                f"start4: all 4 peers committed above height {TARGET_HEIGHT}",
                attempt,
            )
        )
        self.heights["latest"] = latest
        self.heights["min_committed"] = TARGET_HEIGHT

    def phase_verify_state(self) -> None:
        header_hashes = {
            f"node{index}": decode_app_hash(self.rpc(index).app_hash(TARGET_HEIGHT + 1))
            for index in range(VALIDATOR_COUNT)
        }
        if len(set(header_hashes.values())) != 1:
            raise LabError(f"app hash disagreement across peers: {header_hashes}")
        shared = next(iter(header_hashes.values()))
        self.app_hashes.append(
            {
                "height": TARGET_HEIGHT,
                "header_height": TARGET_HEIGHT + 1,
                "shared": shared,
                "values": header_hashes,
                "equal": True,
            }
        )
        for index in range(VALIDATOR_COUNT):
            name = f"node{index}"
            blocks: list[tuple[int, str, int, list[bytes]]] = []
            for height in range(1, TARGET_HEIGHT + 1):
                response = self.rpc(index).result("/block", {"height": str(height)})
                header = dig(response, "block", "header")
                data = dig(response, "block", "data")
                txs = [base64.b64decode(str(tx)) for tx in (data.get("txs") or [])]
                blocks.append(
                    (
                        int(dig(header, "height")),
                        str(dig(header, "chain_id")),
                        bft_time_ms(str(dig(header, "time"))),
                        txs,
                    )
                )
            expected, _result = replay_chain(self.membership, blocks)
            match = expected == header_hashes[name]
            self.replay.append(
                {
                    "node": name,
                    "replayed_through": TARGET_HEIGHT,
                    "expected": expected,
                    "match": match,
                }
            )
            if not match:
                raise LabError(
                    f"{name}: replayed app hash {expected} != committed {header_hashes[name]}"
                )

            def query_attempt(
                node_index: int = index, node_name: str = name
            ) -> dict[str, Any] | None:
                response = dig(
                    self.rpc(node_index).result("/abci_query", {"data": '""'}), "response"
                )
                height = int(dig(response, "height"))
                if height < TARGET_HEIGHT:
                    return None
                value = dig(response, "value")
                if not isinstance(value, str):
                    raise LabError(f"{node_name}: abci_query value was not base64 text")
                digest = decode_app_hash(base64.b64decode(value).decode("ascii"))
                try:
                    header = decode_app_hash(self.rpc(node_index).app_hash(height + 1))
                except RpcError:
                    # The app committed height H before CometBFT persisted block
                    # H+1 (whose header carries app_hash_H); retry on the next poll.
                    return None
                if digest != header:
                    # info() reads the state machine (advanced by FinalizeBlock)
                    # while last_block_height advances only on Commit; between
                    # those calls Query can expose the next block's root under
                    # the previous height. Retry until the pair is consistent.
                    return None
                return {"height": height, "digest": digest, "header_digest": header, "match": True}

            observed = poll_until(
                self.hooks,
                self.deadline,
                30.0,
                f"{name}: live app state matches committed header",
                query_attempt,
            )
            self.queries.append({"node": name, **observed})


def build_report(
    runner: StagingRunner, cleanup: dict[str, Any], duration_s: float
) -> dict[str, Any]:
    """Assemble the sanitized single-host staging report."""
    status = "PASS" if not runner.failures else "FAIL"
    return {
        "schema": SCHEMA,
        "label": LABEL,
        "status": status,
        "failures": list(runner.failures),
        "staging_only": True,
        "not_proved": list(NOT_PROVED),
        "live_transport": True,
        "binary": dict(runner.binary_info),
        "genesis": dict(runner.genesis_info),
        "output_dir": str(runner.output),
        "started_utc": runner.started_utc,
        "finished_utc": runner.finished_utc,
        "duration_s": round(duration_s, 3),
        "target_height": TARGET_HEIGHT,
        "nodes": [
            {
                "index": node.index,
                "node_id": node.node_id,
                "home": str(node.home),
                "p2p_laddr": node.p2p_laddr,
                "rpc_laddr": node.rpc_laddr,
                "abci_laddr": f"tcp://127.0.0.1:{runner.abci_ports[node.index]}",
                "persistent_peers": persistent_peers(runner.nodes, node.index),
            }
            for node in runner.nodes
        ],
        "phases": list(runner.phases),
        "heights": dict(runner.heights),
        "app_hash": list(runner.app_hashes),
        "replay": list(runner.replay),
        "app_query": list(runner.queries),
        "cleanup": dict(cleanup),
    }


def validate_report(report: dict[str, Any]) -> None:
    """Refuse self-contradicting reports."""
    status = report.get("status")
    if status not in ("PASS", "FAIL"):
        raise LabError(f"report status must be PASS or FAIL, got {status!r}")
    if not isinstance(report.get("failures"), list):
        raise LabError("report must carry a failures list")
    phases = report.get("phases")
    if not isinstance(phases, list):
        raise LabError("report must carry a phases list")
    for phase in phases:
        if not isinstance(phase, dict) or phase.get("status") not in (
            "passed",
            "failed",
            "skipped",
        ):
            raise LabError(f"invalid phase entry: {phase!r}")
    names = [phase["name"] for phase in phases]
    if tuple(names) != PHASE_SEQUENCE:
        raise LabError(f"report phases must be exactly {PHASE_SEQUENCE}, got {names}")
    if status == "PASS":
        if report.get("label") != LABEL or report.get("schema") != SCHEMA:
            raise LabError("PASS report has wrong label or schema")
        if report.get("staging_only") is not True or report.get("live_transport") is not True:
            raise LabError("PASS report must be marked staging-only with live transport")
        if report["failures"] or any(phase["status"] != "passed" for phase in phases):
            raise LabError("PASS report with recorded failures or non-passed phases")
        cleanup = report.get("cleanup")
        if not isinstance(cleanup, dict) or not cleanup.get("confirmed_stopped"):
            raise LabError("PASS report without confirmed child cleanup")
        if cleanup.get("errors") or cleanup.get("host_errors"):
            raise LabError("PASS report with cleanup errors")
        if not isinstance(report.get("replay"), list) or len(report["replay"]) != VALIDATOR_COUNT:
            raise LabError("PASS report without replay evidence from all four peers")
    elif not report["failures"]:
        raise LabError("FAIL report with no recorded failure")


def run_staging(
    binary: Path,
    expected_digest: str,
    output: Path,
    whole_timeout: float = DEFAULT_WHOLE_TIMEOUT_S,
    hooks: LabHooks | None = None,
) -> dict[str, Any]:
    """Run the frozen staging, always stop every owned child, write the report."""
    output_path = prepare_output_dir(str(output))
    runner = StagingRunner(binary, expected_digest, output_path, whole_timeout, hooks)
    runner.started_utc = iso_utc(datetime.now(UTC))
    started = runner.hooks.monotonic()
    cleanup: dict[str, Any] = {}
    try:
        for name in PHASE_SEQUENCE:
            if runner.failures:
                runner.record(name, "skipped", "not executed after earlier failure")
                continue
            phase_start = runner.hooks.monotonic()
            try:
                getattr(runner, f"phase_{name}")()
            except (LabError, UsageError, RpcError) as exc:
                runner.failures.append(f"{name}: {exc}")
            except (KeyboardInterrupt, SystemExit) as exc:
                runner.failures.append(f"{name}: interrupted: {type(exc).__name__}: {exc}")
            except Exception as exc:  # noqa: BLE001 - record failure, finish cleanup
                runner.failures.append(f"{name}: unexpected {type(exc).__name__}: {exc}")
            runner.record(
                name,
                "failed" if runner.failures else "passed",
                runner.failures[-1] if runner.failures else "ok",
                runner.hooks.monotonic() - phase_start,
            )
    finally:
        node_cleanup = stop_all(list(runner.processes.values()))
        host_errors: list[str] = []
        for host in runner.hosts:
            try:
                host.stop()
            except Exception as exc:  # noqa: BLE001 - finish owned-host cleanup
                host_errors.append(f"host cleanup failed: {type(exc).__name__}: {exc}")
        cleanup = {
            **node_cleanup,
            "hosts_stopped": len(runner.hosts) if not host_errors else 0,
            "host_errors": host_errors,
            "confirmed_stopped": bool(node_cleanup["confirmed_stopped"] and not host_errors),
        }
    for message in cleanup.get("errors", []):
        runner.failures.append(f"cleanup: {message}")
    if not cleanup.get("confirmed_stopped"):
        runner.failures.append("cleanup: child termination not confirmed")
    runner.finished_utc = iso_utc(datetime.now(UTC))
    report = build_report(runner, cleanup, runner.hooks.monotonic() - started)
    validate_report(report)
    assert_sanitized(json.dumps(report))
    report_path = output_path / REPORT_NAME
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="local_cometbft_staging",
        description="SINGLE-HOST STAGING: four real cometbft validators + Agency ABCI hosts.",
    )
    parser.add_argument(
        "--binary", required=True, help="absolute path to pinned cometbft executable"
    )
    parser.add_argument("--digest", required=True, help="expected SHA-256 of the cometbft binary")
    parser.add_argument("--output", help="new or empty staging output directory (full run only)")
    parser.add_argument(
        "--whole-timeout",
        type=float,
        default=DEFAULT_WHOLE_TIMEOUT_S,
        help=f"whole-run deadline in seconds (default: {DEFAULT_WHOLE_TIMEOUT_S:g})",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="only verify binary presence/digest/version; launch no process",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        validate_whole_timeout(args.whole_timeout)
        if args.verify:
            info = verify_binary(Path(args.binary), args.digest)
            print("SINGLE-HOST STAGING verify: PASS")
            print(f"  binary: {info['path']}")
            print(f"  version: {info['version']} (pinned {info['expected_version']})")
            print(f"  sha256: {info['sha256']}")
            return 0
        if not args.output:
            raise UsageError("--output is required unless --verify is set")
        report = run_staging(Path(args.binary), args.digest, Path(args.output), args.whole_timeout)
    except (LabError, UsageError) as exc:
        if args.verify:
            print(f"SINGLE-HOST STAGING verify: FAIL: {exc}", file=sys.stderr)
        else:
            print(f"SINGLE-HOST STAGING: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"{report['status']} {LABEL}: {Path(args.output) / REPORT_NAME}")
    for phase in report["phases"]:
        print(
            f"  {phase['name']}: {phase['status']} ({phase['duration_s']:.1f}s) {phase['detail']}"
        )
    print(f"  min_committed_height: {report['heights'].get('min_committed')}")
    print(
        f"  committed_app_hash: {report['app_hash'][0]['shared'] if report['app_hash'] else 'n/a'}"
    )
    print(f"  binary_sha256: {report['binary']['sha256']}")
    print(f"  cleanup_confirmed: {report['cleanup']['confirmed_stopped']}")
    for line in report["failures"]:
        print(f"  failure: {line}", file=sys.stderr)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":  # pragma: no cover - manual entry point
    raise SystemExit(main())
