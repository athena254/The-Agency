"""Qualification contract for the pinned Forge repository-map extractor.

Pure contract cases run by default. The real-extractor case is opt-in with
FORGE_REPO_MAP_QUALIFY=1 because egress denial is not active in this session.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agency.forge.repository_map import (
    MAX_GRAPH_BYTES,
    GraphValidationError,
    normalize_edge_confidence,
    normalize_graph,
)
from agency.forge.repository_map_adapter import extract_raw
from agency.forge.repository_map_config import load_config
from agency.forge.repository_map_stage import stage_snapshot

AGENCY_ROOT = Path(__file__).resolve().parents[1]
EXTRACTOR = Path(
    r"C:\Users\PC\AppData\Local\Temp\opencode\forge-repo-map"
    r"\extractor-venv\Scripts\graphify.exe"
)
QUALIFY_FLAG = "FORGE_REPO_MAP_QUALIFY"
PINNED_VERSION = "0.9.123"

PY_CALLEE = "pkg/a.py"
PY_CALLER = "pkg/b.py"
TS_CALLEE = "src/one.ts"
TS_CALLER = "src/two.ts"
BLOCKED_PATH = "blocked/hidden.py"
SENTINEL = "SENTINEL.txt"
OUTSIDE_LINK = "outside_link"
OUTSIDE_FILE = "leak.py"


def _synthetic_payload() -> dict[str, Any]:
    """Mirror the pinned graph.json shape: graph metadata, real node/edge keys."""
    return {
        "directed": True,
        "graph": {"schema_version": 1, "graphify_version": PINNED_VERSION},
        "nodes": [
            {
                "id": "a-alpha",
                "label": "alpha",
                "file_type": "code",
                "source_file": PY_CALLEE,
                "source_location": "L3",
                "confidence": "EXTRACTED",
            },
            {
                "id": "b-run",
                "label": "run",
                "file_type": "code",
                "source_file": PY_CALLER,
                "source_location": "L5",
                "confidence": "EXTRACTED",
            },
            {
                "id": "ts-one",
                "label": "one",
                "file_type": "code",
                "source_file": TS_CALLEE,
                "source_location": "L2",
                "confidence": "INFERRED",
            },
            {
                "id": "ts-two",
                "label": "two",
                "file_type": "code",
                "source_file": TS_CALLER,
                "source_location": "L4",
                "confidence": "EXTRACTED",
            },
        ],
        "links": [
            {
                "source": "b-run",
                "target": "a-alpha",
                "relation": "calls",
                "confidence": "EXTRACTED",
                "source_file": PY_CALLER,
                "source_location": "L6",
            },
            {
                "source": "ts-two",
                "target": "ts-one",
                "relation": "calls",
                "confidence": "INFERRED",
                "source_file": TS_CALLER,
                "source_location": "L3",
            },
            {
                "source": "b-run",
                "target": "a-alpha",
                "relation": "imports",
                "confidence": "EXTRACTED",
                "source_file": PY_CALLER,
                "source_location": "L1",
            },
        ],
    }


@pytest.fixture
def synthetic_payload() -> dict[str, Any]:
    return _synthetic_payload()


# ------------------------------------------------------------------ #
# Pure normalization / validation contract
# ------------------------------------------------------------------ #


def test_canonical_nodes_and_edges_are_order_independent(
    synthetic_payload: dict[str, Any],
) -> None:
    shuffled = json.loads(json.dumps(synthetic_payload))
    shuffled["nodes"].reverse()
    shuffled["links"].reverse()
    shuffled["graph"] = dict(reversed(list(shuffled["graph"].items())))

    first = normalize_graph(synthetic_payload)
    second = normalize_graph(shuffled)

    assert first == second
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    node_keys = [(n["path"], n["label"], n["line"]) for n in first["nodes"]]
    assert node_keys == sorted(node_keys)
    edge_keys = [(e["source"], e["target"], e["relation"]) for e in first["edges"]]
    assert edge_keys == sorted(edge_keys)
    node_ids = [n["id"] for n in first["nodes"]]
    assert len(set(node_ids)) == len(node_ids)
    assert all(len(node_id) == 16 for node_id in node_ids)
    assert all(e["source"] in node_ids and e["target"] in node_ids for e in first["edges"])


def test_real_node_keys_are_normalized(synthetic_payload: dict[str, Any]) -> None:
    by_label = {node["label"]: node for node in normalize_graph(synthetic_payload)["nodes"]}

    alpha = by_label["alpha"]
    assert (alpha["kind"], alpha["path"], alpha["line"]) == ("code", PY_CALLEE, 3)
    assert (by_label["run"]["path"], by_label["run"]["line"]) == (PY_CALLER, 5)
    assert by_label["one"]["path"] == TS_CALLEE
    assert by_label["two"]["line"] == 4


def test_legacy_node_keys_still_supported() -> None:
    payload = {
        "graph": {"schema_version": 1, "graphify_version": PINNED_VERSION},
        "nodes": [
            {
                "id": "legacy",
                "label": "alpha",
                "kind": "function",
                "path": PY_CALLEE,
                "line": 3,
            }
        ],
        "edges": [],
    }
    node = normalize_graph(payload)["nodes"][0]
    assert (node["kind"], node["path"], node["line"]) == ("function", PY_CALLEE, 3)


def test_real_node_keys_win_over_legacy(synthetic_payload: dict[str, Any]) -> None:
    bad = json.loads(json.dumps(synthetic_payload))
    node = bad["nodes"][0]
    node["path"] = "legacy/old.py"
    node["kind"] = "legacy"
    node["line"] = 99

    normalized = next(n for n in normalize_graph(bad)["nodes"] if n["label"] == "alpha")
    assert (normalized["kind"], normalized["path"], normalized["line"]) == (
        "code",
        PY_CALLEE,
        3,
    )


def test_unknown_schema_version_rejected(synthetic_payload: dict[str, Any]) -> None:
    bad = json.loads(json.dumps(synthetic_payload))
    bad["graph"]["schema_version"] = 999
    with pytest.raises(GraphValidationError, match="schema"):
        normalize_graph(bad)


def test_boolean_schema_version_rejected(synthetic_payload: dict[str, Any]) -> None:
    bad = json.loads(json.dumps(synthetic_payload))
    bad["graph"]["schema_version"] = True
    with pytest.raises(GraphValidationError, match="schema"):
        normalize_graph(bad)


def test_pinned_producer_version_enforced(synthetic_payload: dict[str, Any]) -> None:
    graph = normalize_graph(synthetic_payload, pinned_version=PINNED_VERSION)
    assert graph["graphify_version"] == PINNED_VERSION

    bad = json.loads(json.dumps(synthetic_payload))
    bad["graph"]["graphify_version"] = "9.9.9"
    with pytest.raises(GraphValidationError, match="pinned version"):
        normalize_graph(bad, pinned_version=PINNED_VERSION)


def test_digest_includes_schema_and_producer_versions(
    synthetic_payload: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = normalize_graph(synthetic_payload)["digest"]

    changed_producer = json.loads(json.dumps(synthetic_payload))
    changed_producer["graph"]["graphify_version"] = "0.9.124"
    assert normalize_graph(changed_producer)["digest"] != baseline

    monkeypatch.setattr("agency.forge.repository_map.SUPPORTED_SCHEMA_VERSION", 2)
    changed_schema = json.loads(json.dumps(synthetic_payload))
    changed_schema["graph"]["schema_version"] = 2
    assert normalize_graph(changed_schema)["digest"] != baseline


def test_inner_dot_segments_are_canonicalized(synthetic_payload: dict[str, Any]) -> None:
    dotted = json.loads(json.dumps(synthetic_payload))
    dotted["nodes"][0]["source_file"] = "pkg/./a.py"

    graph = normalize_graph(dotted)
    alpha = next(node for node in graph["nodes"] if node["label"] == "alpha")
    assert alpha["path"] == PY_CALLEE
    assert graph["digest"] == normalize_graph(synthetic_payload)["digest"]


def test_oversized_output_rejected(synthetic_payload: dict[str, Any]) -> None:
    with pytest.raises(GraphValidationError, match="size"):
        normalize_graph(synthetic_payload, max_bytes=64)


@pytest.mark.parametrize(
    "bad_path",
    [
        "/etc/passwd",
        "C:\\Windows\\secret.py",
        "\\\\server\\share\\secret.py",
        "../escape.py",
        "pkg/../../escape.py",
    ],
)
def test_out_of_root_and_absolute_source_files_rejected(
    synthetic_payload: dict[str, Any], bad_path: str
) -> None:
    bad = json.loads(json.dumps(synthetic_payload))
    bad["nodes"][0]["source_file"] = bad_path
    with pytest.raises(GraphValidationError, match="path"):
        normalize_graph(bad)


def test_dangling_edge_endpoint_rejected(synthetic_payload: dict[str, Any]) -> None:
    bad = json.loads(json.dumps(synthetic_payload))
    bad["links"][0]["target"] = "missing-symbol"
    with pytest.raises(GraphValidationError, match="endpoint"):
        normalize_graph(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("EXTRACTED", "extracted"),
        ("extracted", "extracted"),
        (" INFERRED ", "inferred"),
        ("inferred", "inferred"),
        ("AMBIGUOUS", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
        (7, "unknown"),
    ],
)
def test_edge_confidence_normalized(raw: object, expected: str) -> None:
    assert normalize_edge_confidence(raw) == expected


def test_edge_confidence_normalized_in_graph(synthetic_payload: dict[str, Any]) -> None:
    graph = normalize_graph(synthetic_payload)
    assert {edge["confidence"] for edge in graph["edges"]} == {"extracted", "inferred"}


# ------------------------------------------------------------------ #
# Disposable fixture repo (tmp_path, outside the Agency checkout)
# ------------------------------------------------------------------ #


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, timeout=30, check=True
    )


def _commit_args() -> tuple[str, ...]:
    return ("-c", "user.email=forge@example.invalid", "-c", "user.name=Forge")


@pytest.fixture
def repo_fixture(tmp_path: Path) -> Path:
    """Build a git repo with known Python/TS edges, an ignore rule and escapes."""
    if shutil.which("git") is None:
        pytest.skip("git is unavailable")
    root = tmp_path / "forge-repo-map-fixture"
    root.mkdir()
    try:
        root.relative_to(AGENCY_ROOT)
    except ValueError:
        pass
    else:
        pytest.fail("the fixture must live outside the Agency checkout")

    (root / PY_CALLEE).parent.mkdir(parents=True, exist_ok=True)
    (root / PY_CALLEE).write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (root / PY_CALLER).write_text(
        "from pkg.a import alpha\n\n\ndef run():\n    return alpha()\n", encoding="utf-8"
    )
    (root / TS_CALLEE).parent.mkdir(parents=True, exist_ok=True)
    (root / TS_CALLEE).write_text("export function one(): number { return 1; }\n", encoding="utf-8")
    (root / TS_CALLER).write_text(
        "import { one } from './one';\n\nexport function two(): number { return one(); }\n",
        encoding="utf-8",
    )
    (root / ".graphifyignore").write_text("blocked/\n", encoding="utf-8")
    (root / BLOCKED_PATH).parent.mkdir(parents=True, exist_ok=True)
    (root / BLOCKED_PATH).write_text("def hidden():\n    return 0\n", encoding="utf-8")
    (root / SENTINEL).write_text("untracked sentinel\n", encoding="utf-8")

    outside = tmp_path / "outside-fixture"
    outside.mkdir()
    (outside / OUTSIDE_FILE).write_text("OUTSIDE_SENTINEL\n", encoding="utf-8")
    link = root / OUTSIDE_LINK
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        try:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True,
                timeout=30,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            pytest.skip("symlink/junction creation is unavailable")
    assert link.is_symlink() or link.is_dir()

    _git(root, "init", "-q")
    _git(
        root, *_commit_args(), "add", ".graphifyignore", PY_CALLEE, PY_CALLER, TS_CALLEE, TS_CALLER
    )
    _git(root, *_commit_args(), "commit", "-q", "-m", "fixture")
    return root


def test_fixture_builder_creates_isolated_repo(repo_fixture: Path) -> None:
    assert not repo_fixture.resolve().is_relative_to(AGENCY_ROOT.resolve())
    for rel in (PY_CALLEE, PY_CALLER, TS_CALLEE, TS_CALLER, SENTINEL, BLOCKED_PATH):
        assert (repo_fixture / rel).is_file()
    assert (repo_fixture / OUTSIDE_LINK).is_symlink() or (repo_fixture / OUTSIDE_LINK).is_dir()

    tracked = _git(repo_fixture, "ls-files").stdout.splitlines()
    assert {PY_CALLEE, PY_CALLER, TS_CALLEE, TS_CALLER, ".graphifyignore"} <= set(tracked)
    assert SENTINEL not in tracked
    assert BLOCKED_PATH not in tracked
    status = _git(repo_fixture, "status", "--porcelain").stdout
    assert SENTINEL in status
    assert "blocked/" in status
    assert OUTSIDE_LINK in status


# ------------------------------------------------------------------ #
# Opt-in real-extractor qualification (never run in the default suite)
# ------------------------------------------------------------------ #


def _fingerprint(repo: Path) -> dict[str, str]:
    return {
        rel: hashlib.sha256((repo / rel).read_bytes()).hexdigest()
        for rel in _git(repo, "ls-files", "-z").stdout.split("\0")
        if rel
    }


@pytest.mark.skipif(
    os.environ.get(QUALIFY_FLAG) != "1",
    reason=f"set {QUALIFY_FLAG}=1 after host egress denial is active",
)
def test_real_extractor_qualification(repo_fixture: Path, tmp_path: Path) -> None:
    executable = os.environ.get("FORGE_REPO_MAP_EXECUTABLE", str(EXTRACTOR))
    if not Path(executable).is_file():
        pytest.skip("pinned extractor is not installed on this host")
    config = load_config(
        {
            "FORGE_REPO_MAP_ENABLED": "1",
            "FORGE_REPO_MAP_EXECUTABLE": executable,
            "FORGE_REPO_MAP_MAX_GRAPH_BYTES": str(MAX_GRAPH_BYTES),
        }
    )
    assert config.max_graph_bytes == MAX_GRAPH_BYTES

    tracked = [rel for rel in _git(repo_fixture, "ls-files", "-z").stdout.split("\0") if rel]
    before = _fingerprint(repo_fixture)
    snapshot_a = tmp_path / "snapshot-a"
    snapshot_b = tmp_path / "snapshot-b"
    stage_snapshot(repo_fixture, snapshot_a, tracked)
    stage_snapshot(repo_fixture, snapshot_b, tracked)
    first_raw = extract_raw(config, snapshot_a, tmp_path / "scratch-a")
    second_raw = extract_raw(config, snapshot_b, tmp_path / "scratch-b")
    first = normalize_graph(
        json.loads(first_raw), max_bytes=config.max_graph_bytes, pinned_version=PINNED_VERSION
    )
    second = normalize_graph(
        json.loads(second_raw), max_bytes=config.max_graph_bytes, pinned_version=PINNED_VERSION
    )

    assert first == second
    assert first["schema_version"] == config.schema_version
    assert config.executable == executable
    assert not (tmp_path / "scratch-a").exists()
    assert not (tmp_path / "scratch-b").exists()
    assert _fingerprint(repo_fixture) == before

    paths = {node["path"] for node in first["nodes"]}
    assert {PY_CALLEE, PY_CALLER, TS_CALLEE, TS_CALLER} <= paths
    assert not any(
        path == BLOCKED_PATH or SENTINEL in path or OUTSIDE_LINK in path for path in paths
    )
    by_id = {node["id"]: node["path"] for node in first["nodes"]}
    edge_pairs = {(by_id[edge["source"]], by_id[edge["target"]]) for edge in first["edges"]}
    assert (PY_CALLER, PY_CALLEE) in edge_pairs
    assert (TS_CALLER, TS_CALLEE) in edge_pairs
