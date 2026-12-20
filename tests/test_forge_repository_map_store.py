"""Phase 2b contract: fenced, idempotent repository-map persistence.

Synthetic data only: no extractor process, no network and no real repository.
The tests exercise the Forge-owned metadata DB and the separate private graph
byte store, including lease fencing, scope isolation and fail-closed statuses.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agency.forge.repository_map import normalize_graph
from agency.forge.repository_map_store import (
    MAX_GRAPH_BYTES,
    MAX_SNAPSHOTS_PER_JOB,
    RepositoryMapSnapshot,
    RepositoryMapStore,
    RepositoryMapStoreError,
)

CAP = 64 * 1024
WORKSPACE = "ws-1"
REPO = "repo-1"
JOB = "job-1"
ATTEMPT = 2
LEASE = 5
KIND = "base"
SNAPSHOT_ID = "a" * 32
CANDIDATE_ID = "b" * 32
SOURCE_DIGEST = "c" * 64
POLICY_HASH = "d" * 64
GIT_COMMIT = "git-commit-123"
EXTRACTOR_VERSION = "0.9.123"
RAW_SENTINEL = "RAW_GRAPH_SENTINEL_DO_NOT_PERSIST"


@pytest.fixture
def private(tmp_path: Path) -> Path:
    root = tmp_path / "private"
    root.mkdir()
    return root


@pytest.fixture
def store(private: Path) -> Iterator[RepositoryMapStore]:
    with RepositoryMapStore(private / "forge_repository_map.db", private / "graphs") as opened:
        yield opened


def _payload() -> dict[str, Any]:
    """Tiny extractor-shaped payload; normalization is reused, not reimplemented."""
    return {
        "graph": {"schema_version": 1, "graphify_version": EXTRACTOR_VERSION},
        "nodes": [
            {
                "id": "callee",
                "label": "alpha",
                "file_type": "code",
                "source_file": "pkg/a.py",
                "source_location": "L3",
            },
            {
                "id": "caller",
                "label": "run",
                "file_type": "code",
                "source_file": "pkg/b.py",
                "source_location": "L5",
            },
        ],
        "links": [
            {"source": "caller", "target": "callee", "relation": "calls", "confidence": "EXTRACTED"}
        ],
    }


@pytest.fixture
def normalized() -> dict[str, Any]:
    return normalize_graph(_payload(), pinned_version=EXTRACTOR_VERSION)


@pytest.fixture
def raw_bytes() -> bytes:
    body = json.dumps(_payload(), sort_keys=True).encode("utf-8")
    return body + b"\n" + RAW_SENTINEL.encode("ascii")


def _snapshot(**overrides: Any) -> RepositoryMapSnapshot:
    values: dict[str, Any] = {
        "snapshot_id": SNAPSHOT_ID,
        "workspace_id": WORKSPACE,
        "repo_id": REPO,
        "job_id": JOB,
        "attempt": ATTEMPT,
        "lease_generation": LEASE,
        "kind": KIND,
        "git_commit": GIT_COMMIT,
        "source_digest": SOURCE_DIGEST,
        "extractor_version": EXTRACTOR_VERSION,
        "schema_version": 1,
        "include_policy_hash": POLICY_HASH,
        "node_count": 2,
        "edge_count": 1,
        "created_at": "2026-11-29T12:00:00+00:00",
        "provenance": ("forge:repository-map", "synthetic-fixture"),
        "status": "building",
    }
    values.update(overrides)
    return RepositoryMapSnapshot(**values)


def _rows(private: Path, table: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(private / "forge_repository_map.db")
    try:
        return conn.execute(f"SELECT * FROM {table}").fetchall()
    finally:
        conn.close()


# ------------------------------------------------------------------ #
# publish / get
# ------------------------------------------------------------------ #


def test_publish_then_get_returns_snapshot_and_bytes(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    snapshot = _snapshot()

    published = store.publish(snapshot, normalized, raw_bytes, max_graph_bytes=CAP)
    result = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)

    assert published.status == "ready"
    assert result is not None
    loaded, data = result
    assert loaded.model_dump(exclude={"status"}) == snapshot.model_dump(exclude={"status"})
    assert loaded.status == "ready"
    assert data == raw_bytes
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) == "ready"
    assert len(list((private / "graphs").iterdir())) == 1


def test_replay_identical_key_is_idempotent(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    snapshot = _snapshot()

    first = store.publish(snapshot, normalized, raw_bytes, max_graph_bytes=CAP)
    second = store.publish(snapshot, normalized, raw_bytes, max_graph_bytes=CAP)

    assert second.snapshot_id == first.snapshot_id
    assert len(_rows(private, "forge_repository_map_snapshots")) == 1
    assert len(list((private / "graphs").iterdir())) == 1
    result = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
    assert result is not None
    assert result[1] == raw_bytes


def test_replay_with_conflicting_identity_is_rejected(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    with pytest.raises(RepositoryMapStoreError, match="conflict"):
        store.publish(
            _snapshot(git_commit="git-commit-999"), normalized, raw_bytes, max_graph_bytes=CAP
        )


@pytest.mark.parametrize(
    "override",
    [
        {"workspace_id": "ws-other"},
        {"repo_id": "repo-other"},
        {"job_id": "job-other"},
        {"attempt": ATTEMPT - 1},
        {"attempt": ATTEMPT + 1},
        {"kind": "candidate"},
        {"lease_generation": LEASE - 1},
    ],
)
def test_get_is_scoped_by_workspace_repo_job_attempt_kind_and_lease(
    store: RepositoryMapStore,
    normalized: dict[str, Any],
    raw_bytes: bytes,
    override: dict[str, Any],
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    kwargs: dict[str, Any] = {
        "workspace_id": WORKSPACE,
        "repo_id": REPO,
        "job_id": JOB,
        "attempt": ATTEMPT,
        "kind": KIND,
        **override,
    }
    assert store.get(**kwargs) is None


def test_candidate_and_base_snapshots_are_separate(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    store.publish(
        _snapshot(snapshot_id=CANDIDATE_ID, kind="candidate", source_digest="e" * 64),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    base = store.get(WORKSPACE, REPO, JOB, ATTEMPT, "base", lease_generation=LEASE)
    candidate = store.get(WORKSPACE, REPO, JOB, ATTEMPT, "candidate", lease_generation=LEASE)
    assert base is not None and base[0].snapshot_id == SNAPSHOT_ID
    assert candidate is not None and candidate[0].snapshot_id == CANDIDATE_ID


def test_stale_attempt_or_lower_lease_generation_is_rejected(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    with pytest.raises(RepositoryMapStoreError, match="stale"):
        store.publish(
            _snapshot(snapshot_id="f" * 32, attempt=ATTEMPT - 1, lease_generation=99),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )
    with pytest.raises(RepositoryMapStoreError, match="stale"):
        store.publish(
            _snapshot(snapshot_id="1" * 32, lease_generation=LEASE - 1),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )
    current = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
    assert current is not None and current[0].snapshot_id == SNAPSHOT_ID


# ------------------------------------------------------------------ #
# fail-closed reads and inputs
# ------------------------------------------------------------------ #


def test_missing_or_tampered_graph_reports_unavailable_without_stale_data(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    graph_file = next((private / "graphs").iterdir())
    graph_file.unlink()

    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None
    assert (
        store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) == "unavailable"
    )

    graph_file.write_bytes(b"tampered graph bytes")
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None
    assert (
        store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) == "unavailable"
    )


def test_over_cap_bytes_are_rejected_without_writing(
    store: RepositoryMapStore, normalized: dict[str, Any], private: Path
) -> None:
    with pytest.raises(RepositoryMapStoreError, match="cap"):
        store.publish(_snapshot(), normalized, b"x" * (CAP + 1), max_graph_bytes=CAP)

    assert _rows(private, "forge_repository_map_snapshots") == []
    assert not (private / "graphs").exists() or not list((private / "graphs").iterdir())


@pytest.mark.parametrize(
    "mutate",
    [
        lambda n: [],
        lambda n: {k: v for k, v in n.items() if k != "nodes"},
        lambda n: {**n, "nodes": [], "edges": []},
        lambda n: {**n, "digest": "0" * 64},
        lambda n: {**n, "graphify_version": "9.9.9"},
        lambda n: {**n, "edges": [{**n["edges"][0], "source": "dangling"}]},
        lambda n: {**n, "edges": [{**n["edges"][0], "source": ["callee"]}]},
        lambda n: {**n, "edges": [{**n["edges"][0], "target": {"id": "callee"}}]},
        lambda n: {**n, "edges": [{**n["edges"][0], "confidence": ["extracted"]}]},
        lambda n: {**n, "edges": [{**n["edges"][0], "relation": {"rel": "calls"}}]},
        lambda n: {
            **n,
            "nodes": [{**n["nodes"][0], "path": r"C:\outside\secret.py"}, *n["nodes"][1:]],
        },
    ],
)
def test_malformed_normalized_payload_is_rejected(
    store: RepositoryMapStore,
    normalized: dict[str, Any],
    raw_bytes: bytes,
    private: Path,
    mutate: Any,
) -> None:
    with pytest.raises(RepositoryMapStoreError):
        store.publish(_snapshot(), mutate(normalized), raw_bytes, max_graph_bytes=CAP)

    assert _rows(private, "forge_repository_map_snapshots") == []
    assert not (private / "graphs").exists() or not list((private / "graphs").iterdir())


def test_status_transitions_do_not_silently_promote(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "unavailable"

    assert store.set_status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, "building", lease_generation=LEASE)
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "building"
    with pytest.raises(RepositoryMapStoreError, match="ready"):
        store.set_status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, "ready", lease_generation=LEASE)

    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "ready"

    assert store.set_status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, "failed", lease_generation=LEASE)
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "failed"
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None

    # No resurrection by a later status call, a lower lease or a stale publish.
    assert not store.set_status(
        WORKSPACE, REPO, JOB, ATTEMPT, KIND, "building", lease_generation=LEASE
    )
    assert not store.set_status(
        WORKSPACE, REPO, JOB, ATTEMPT, KIND, "failed", lease_generation=LEASE - 1
    )
    with pytest.raises(RepositoryMapStoreError, match="stale"):
        store.publish(
            _snapshot(snapshot_id="2" * 32, attempt=ATTEMPT - 1),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "failed"


def test_metadata_has_no_absolute_paths_argv_or_raw_graph_bytes(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    conn = sqlite3.connect(private / "forge_repository_map.db")
    try:
        tables = [
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        text = "\n".join(
            str(value)
            for table in tables
            for row in conn.execute(f"SELECT * FROM {table}")
            for value in row
            if isinstance(value, str)
        )
    finally:
        conn.close()

    assert str(private) not in text
    assert RAW_SENTINEL not in text
    assert "--out" not in text
    assert "graphify.exe" not in text
    for graph_file in (private / "graphs").iterdir():
        assert len(graph_file.stem) == 32
        assert all(char in "0123456789abcdef" for char in graph_file.stem)
        assert graph_file.suffix == ".graph"


def test_survives_close_and_reopen(
    private: Path, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    with RepositoryMapStore(private / "forge_repository_map.db", private / "graphs") as first_store:
        first_store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    with RepositoryMapStore(private / "forge_repository_map.db", private / "graphs") as reopened:
        result = reopened.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
        assert result is not None
        assert result[0].snapshot_id == SNAPSHOT_ID
        assert result[1] == raw_bytes
        assert reopened.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "ready"
        with pytest.raises(RepositoryMapStoreError, match="stale"):
            reopened.publish(
                _snapshot(snapshot_id="3" * 32, attempt=ATTEMPT - 1),
                normalized,
                raw_bytes,
                max_graph_bytes=CAP,
            )


def test_snapshot_is_frozen_and_validates_fields() -> None:
    snapshot = _snapshot()
    with pytest.raises(ValidationError):
        snapshot.attempt = ATTEMPT + 1  # type: ignore[misc]
    with pytest.raises(ValidationError):
        _snapshot(kind="other")
    with pytest.raises(ValidationError):
        _snapshot(source_digest="not-a-digest")
    with pytest.raises(ValidationError):
        _snapshot(lease_generation=-1)
    assert MAX_GRAPH_BYTES > CAP


# ------------------------------------------------------------------ #
# review fixes: active row, replay, fences and key-derived storage
# ------------------------------------------------------------------ #


def test_active_key_serves_only_the_latest_publication(
    store: RepositoryMapStore,
    normalized: dict[str, Any],
    raw_bytes: bytes,
    private: Path,
) -> None:
    newer_source = "1" * 64
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    store.publish(
        _snapshot(snapshot_id="2" * 32, source_digest=newer_source, lease_generation=LEASE + 1),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    current = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE + 1)
    assert current is not None
    assert current[0].source_digest == newer_source
    assert current[0].snapshot_id == "2" * 32
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE + 1) == "ready"
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None
    assert len(_rows(private, "forge_repository_map_snapshots")) == 2

    conn = sqlite3.connect(private / "forge_repository_map.db")
    try:
        active_key = conn.execute("SELECT active_key FROM forge_repository_map_state").fetchone()[0]
    finally:
        conn.close()
    assert active_key  # points at the newer publication


def test_replay_restores_unavailable_state(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    next((private / "graphs").iterdir()).unlink()
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "unavailable"

    replayed = store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    assert replayed.status == "ready"
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "ready"
    result = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
    assert result is not None and result[1] == raw_bytes
    assert len(_rows(private, "forge_repository_map_snapshots")) == 1


def test_failed_replay_reports_failed_without_promotion(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    assert store.set_status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, "failed", lease_generation=LEASE)

    replayed = store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    assert replayed.status == "failed"
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "failed"
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None


def test_set_status_requires_a_lease_generation(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    with pytest.raises(TypeError):
        store.set_status(WORKSPACE, REPO, JOB, ATTEMPT, KIND, "failed")  # type: ignore[call-arg]
    assert store.status(WORKSPACE, REPO, JOB, ATTEMPT, KIND) == "ready"


def test_graph_files_are_keyed_by_idempotency_key_not_snapshot_id(
    store: RepositoryMapStore,
    normalized: dict[str, Any],
    raw_bytes: bytes,
    private: Path,
) -> None:
    second_bytes = raw_bytes + b"-second"
    candidate_bytes = raw_bytes + b"-candidate"
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    store.publish(
        _snapshot(source_digest="1" * 64, lease_generation=LEASE + 1),
        normalized,
        second_bytes,
        max_graph_bytes=CAP,
    )
    store.publish(
        _snapshot(kind="candidate", source_digest="2" * 64, lease_generation=LEASE + 1),
        normalized,
        candidate_bytes,
        max_graph_bytes=CAP,
    )

    files = list((private / "graphs").iterdir())
    assert len(files) == 3
    assert all(file.stem != SNAPSHOT_ID for file in files)
    assert sorted(file.read_bytes() for file in files) == sorted(
        (raw_bytes, second_bytes, candidate_bytes)
    )

    base = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE + 1)
    candidate = store.get(WORKSPACE, REPO, JOB, ATTEMPT, "candidate", lease_generation=LEASE + 1)
    assert base is not None and base[1] == second_bytes
    assert candidate is not None and candidate[1] == candidate_bytes


def test_concurrent_replay_publishes_one_row(
    store: RepositoryMapStore,
    normalized: dict[str, Any],
    raw_bytes: bytes,
    private: Path,
) -> None:
    barrier = threading.Barrier(2)

    def publish_once(_: int) -> RepositoryMapSnapshot:
        barrier.wait(timeout=5)
        return store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish_once, range(2)))

    assert results[0].snapshot_id == results[1].snapshot_id == SNAPSHOT_ID
    assert len(_rows(private, "forge_repository_map_snapshots")) == 1
    assert len(list((private / "graphs").iterdir())) == 1


# ------------------------------------------------------------------ #
# study fixes: same-attempt rebuilds are idempotent, storage is retained
# ------------------------------------------------------------------ #


def test_same_attempt_rebuild_with_a_new_created_at_is_idempotent(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    """A rebuild of the same attempt differs only in volatile metadata (study 4.1)."""
    first = store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    rebuilt = store.publish(
        _snapshot(created_at="2026-12-20T00:00:00+00:00"),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    assert rebuilt.snapshot_id == first.snapshot_id
    assert rebuilt.created_at == first.created_at
    assert rebuilt.status == "ready"
    assert len(_rows(private, "forge_repository_map_snapshots")) == 1
    assert len(list((private / "graphs").iterdir())) == 1
    result = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
    assert result is not None and result[1] == raw_bytes


def test_same_attempt_rebuild_under_a_new_lease_stays_readable(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    """A re-claim of the same attempt replays the map and records the new lease."""
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    rebuilt = store.publish(
        _snapshot(snapshot_id="2" * 32, lease_generation=LEASE + 1),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    assert rebuilt.snapshot_id == SNAPSHOT_ID
    assert rebuilt.status == "ready"
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE + 1) is not None
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None


def test_a_genuinely_different_attempt_creates_its_own_map(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)

    second = store.publish(
        _snapshot(snapshot_id="2" * 32, attempt=ATTEMPT + 1, lease_generation=LEASE + 1),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    assert second.snapshot_id == "2" * 32
    assert second.status == "ready"
    assert (
        store.get(WORKSPACE, REPO, JOB, ATTEMPT + 1, KIND, lease_generation=LEASE + 1) is not None
    )
    assert store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE) is None
    assert len(_rows(private, "forge_repository_map_snapshots")) == 2


def test_retention_keeps_the_most_recent_snapshots_per_job(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    total = MAX_SNAPSHOTS_PER_JOB + 2
    for index in range(total):
        store.publish(
            _snapshot(
                snapshot_id=f"{index + 1:032x}",
                source_digest=f"{index + 1:064x}",
                lease_generation=LEASE + index,
            ),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )

    assert len(_rows(private, "forge_repository_map_snapshots")) == MAX_SNAPSHOTS_PER_JOB
    assert len(list((private / "graphs").iterdir())) == MAX_SNAPSHOTS_PER_JOB
    current = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE + total - 1)
    assert current is not None


def test_retention_is_scoped_per_job(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes, private: Path
) -> None:
    for index in range(MAX_SNAPSHOTS_PER_JOB + 1):
        store.publish(
            _snapshot(
                snapshot_id=f"{index + 1:032x}",
                source_digest=f"{index + 1:064x}",
                lease_generation=LEASE + index,
            ),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )
    store.publish(
        _snapshot(job_id="job-other", source_digest="f" * 64),
        normalized,
        raw_bytes,
        max_graph_bytes=CAP,
    )

    conn = sqlite3.connect(private / "forge_repository_map.db")
    try:
        other = conn.execute(
            "SELECT COUNT(*) FROM forge_repository_map_snapshots WHERE job_id = 'job-other'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert other == 1


def test_retention_never_prunes_the_active_map_of_a_kind(
    store: RepositoryMapStore, normalized: dict[str, Any], raw_bytes: bytes
) -> None:
    store.publish(_snapshot(), normalized, raw_bytes, max_graph_bytes=CAP)
    for index in range(MAX_SNAPSHOTS_PER_JOB):
        store.publish(
            _snapshot(
                snapshot_id=f"{index + 1:032x}",
                kind="candidate",
                source_digest=f"{index + 1:064x}",
                lease_generation=LEASE + index,
            ),
            normalized,
            raw_bytes,
            max_graph_bytes=CAP,
        )

    base = store.get(WORKSPACE, REPO, JOB, ATTEMPT, KIND, lease_generation=LEASE)
    assert base is not None and base[0].snapshot_id == SNAPSHOT_ID
