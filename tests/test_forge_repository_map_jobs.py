"""Phase 3 contract: connect repository-map preparation to Forge jobs.

Synthetic extractor results only: no real extractor process and no network.
The tests exercise the job hook service, the two orchestration hooks and the
bounded work-order context, including attempt fencing and fail-closed statuses.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from agency.forge import repository_map_jobs as jobs_mod
from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.repository_map import MAX_GRAPH_BYTES, normalize_graph
from agency.forge.repository_map_adapter import RepositoryMapUnavailable, _scrubbed_env
from agency.forge.repository_map_config import RepositoryMapConfig
from agency.forge.repository_map_jobs import (
    FORGE_WORKSPACE_ID,
    MAX_SUMMARY_CHARS,
    MAX_SUMMARY_NODES,
    RepositoryMapJobs,
    map_evidence_report_id,
    repo_id_for,
    scratch_root_for,
    store_paths,
)
from agency.forge.repository_map_stage import stage_snapshot
from agency.forge.repository_map_store import (
    RepositoryMapSnapshot,
    RepositoryMapStore,
    RepositoryMapStoreError,
)
from agency.forge.security_scan import SecurityReport
from agency.forge.work_order import WorkOrder, render_work_order

RAW_SENTINEL = "RAW_GRAPH_SENTINEL_DO_NOT_LEAK"
PINNED_VERSION = "0.9.123"
WORKSPACE = FORGE_WORKSPACE_ID
REPO_ID = "repo-fixture"
JOB = "job-map-1"
TRACKED = ("pkg/a.py", "pkg/b.py")


def _write(root: Path, name: str, text: str) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def private(tmp_path: Path) -> Path:
    root = tmp_path / "private"
    root.mkdir()
    return root


@pytest.fixture
def store(private: Path) -> RepositoryMapStore:
    db, graphs = store_paths(private / "jobs.db")
    with RepositoryMapStore(db, graphs) as opened:
        yield opened


@pytest.fixture
def fake_exe(tmp_path: Path) -> Path:
    exe = tmp_path / "tools" / "graphify.exe"
    _write(exe, "", "stub")
    return exe


@pytest.fixture
def enabled_config(fake_exe: Path) -> RepositoryMapConfig:
    return RepositoryMapConfig(enabled=True, executable=str(fake_exe))


def _fake_extractor(calls: list[tuple[Path, Path]]) -> Callable[..., bytes]:
    """Build a deterministic extractor-shaped payload from the staged files."""

    def extract(_config: RepositoryMapConfig, snapshot: Path, scratch: Path) -> bytes:
        snap, work = Path(snapshot), Path(scratch)
        calls.append((snap, work))
        nodes: list[dict[str, str]] = []
        for path in sorted(snap.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(snap).as_posix()
            label = "sym_" + path.stem + "_" + hashlib.sha256(path.read_bytes()).hexdigest()[:8]
            nodes.append(
                {
                    "id": rel,
                    "label": label,
                    "file_type": "code",
                    "source_file": rel,
                    "source_location": "L1",
                }
            )
        links = [
            {
                "source": node["id"],
                "target": nodes[0]["id"],
                "relation": "imports",
                "confidence": "EXTRACTED",
            }
            for node in nodes[1:]
        ]
        payload = {
            "graph": {"schema_version": 1, "graphify_version": PINNED_VERSION},
            "nodes": nodes,
            "links": links,
        }
        raw = json.dumps(payload, sort_keys=True).encode("utf-8") + b"\n" + RAW_SENTINEL.encode()
        out = work / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "graph.json").write_bytes(raw)
        return raw

    return extract


def _report(*, worktree: str = "", changed: tuple[str, ...] = ("pkg/b.py",)) -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = worktree or "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0,
        changed_paths=changed,
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=1,
            skipped_files=0,
        ),
        gate="PASS",  # type: ignore[arg-type]
    )


def _enable(monkeypatch: pytest.MonkeyPatch, fake_exe: Path) -> None:
    monkeypatch.setenv("FORGE_REPO_MAP_ENABLED", "1")
    monkeypatch.setenv("FORGE_REPO_MAP_EXECUTABLE", str(fake_exe))


def _init_git_repo(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        _write(repo, name, text)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, timeout=30)
    subprocess.run(
        ["git", "-C", str(repo), "add", *files], check=True, capture_output=True, timeout=30
    )


# ------------------------------------------------------------------ #
# 1. disabled config is a complete no-op
# ------------------------------------------------------------------ #


def test_disabled_config_does_not_stage_extract_or_touch_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_exe: Path
) -> None:
    monkeypatch.setattr(
        jobs_mod, "stage_snapshot", lambda *_a, **_k: pytest.fail("staged while disabled")
    )
    monkeypatch.setattr(
        jobs_mod, "extract_raw", lambda *_a, **_k: pytest.fail("extracted while disabled")
    )

    class _SpyStore:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"store.{name} called while disabled")

    disabled = RepositoryMapConfig(enabled=False)
    service = RepositoryMapJobs(cast(Any, _SpyStore()))
    result = service.request_base(
        JOB,
        1,
        1,
        WORKSPACE,
        REPO_ID,
        tmp_path,
        TRACKED,
        disabled,
        tmp_path / "scratch",
    )
    assert result.status == "unavailable"
    assert result.snapshot_id == ""
    assert result.reason == "disabled"
    assert service.summary(WORKSPACE, REPO_ID, JOB, 1, 1, config=disabled) == ""

    order = WorkOrder(title="t", task="x", repo=str(tmp_path))
    assert render_work_order(order, map_context="") == render_work_order(order)


# ------------------------------------------------------------------ #
# 2. healthy base map: binding, work-order context and evidence reference
# ------------------------------------------------------------------ #


def test_healthy_base_map_binds_attempt_and_attaches_evidence_reference(
    tmp_path: Path, fake_exe: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"pkg/a.py": "def alpha(): pass\n", "pkg/b.py": "def run(): pass\n"})
    calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(jobs_mod, "extract_raw", _fake_extractor(calls))
    _enable(monkeypatch, fake_exe)
    orders: list[str] = []

    def runner(*args: Any, **_kwargs: Any) -> ExternalAgentReport:
        orders.append(str(args[2]))
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        heartbeat_interval_s=0.0,
    )
    try:
        job = ops.submit("Add x", "task", str(repo))
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.AWAITING_HUMAN, done.failure_detail
    finally:
        ops.close()

    assert calls, "the base hook did not reach the extractor"
    assert "REPOSITORY MAP" in orders[0]
    map_block = orders[0].split("REPOSITORY MAP (", 1)[1].split("\n\n", 1)[0]
    assert RAW_SENTINEL not in map_block
    assert str(tmp_path) not in map_block

    db, graphs = store_paths(tmp_path / "jobs.db")
    with RepositoryMapStore(db, graphs) as reopened:
        entry = reopened.get(
            WORKSPACE,
            repo_id_for(repo),
            job.job_id,
            done.attempts,
            "base",
            lease_generation=done.lease_gen,
        )
        assert entry is not None
        snapshot, raw = entry
        assert snapshot.attempt == done.attempts
        assert snapshot.lease_generation == done.lease_gen
        assert snapshot.workspace_id == WORKSPACE
        assert snapshot.repo_id == repo_id_for(repo)
        assert RAW_SENTINEL.encode("utf-8") in raw

    evidence = EvidenceStore(str(tmp_path / "evidence.db"))
    try:
        report = evidence.load(map_evidence_report_id(job.job_id, done.attempts, "base"))
        assert report is not None
        reference = next(c for c in report.caveats if c.startswith("repository-map:base:"))
        digest = normalize_graph(json.loads(raw.split(b"\n")[0]))["digest"]
        assert snapshot.snapshot_id in reference
        assert digest[:16] in reference
        assert "not_a_gate_result" in report.caveats
    finally:
        evidence.close()


# ------------------------------------------------------------------ #
# 3. candidate with a changed dependency; readable after worktree removal
# ------------------------------------------------------------------ #


def test_candidate_differs_from_base_and_survives_worktree_removal(
    store: RepositoryMapStore, private: Path, enabled_config: RepositoryMapConfig, tmp_path: Path
) -> None:
    calls: list[tuple[Path, Path]] = []
    service = RepositoryMapJobs(store, extractor=_fake_extractor(calls))
    base_repo = tmp_path / "base"
    candidate = tmp_path / "worktree"
    _write(base_repo, "pkg/a.py", "def alpha(): pass\n")
    _write(base_repo, "pkg/b.py", "def run(): return alpha()\n")
    _write(candidate, "pkg/a.py", "def alpha(): pass\n")
    _write(candidate, "pkg/b.py", "def run(): return other()\n")

    base = service.request_base(
        JOB, 3, 7, WORKSPACE, REPO_ID, base_repo, TRACKED, enabled_config, scratch_root_for(private)
    )
    cand = service.request_candidate(
        JOB, 3, 7, WORKSPACE, REPO_ID, candidate, TRACKED, enabled_config, scratch_root_for(private)
    )
    assert base.status == "ready"
    assert cand.status == "ready"
    assert cand.source_digest != base.source_digest
    assert cand.graph_digest != base.graph_digest

    shutil.rmtree(candidate)
    with RepositoryMapStore(*store_paths(private / "jobs.db")) as reopened:
        loaded_base = reopened.get(WORKSPACE, REPO_ID, JOB, 3, "base", lease_generation=7)
        loaded_candidate = reopened.get(WORKSPACE, REPO_ID, JOB, 3, "candidate", lease_generation=7)
        assert loaded_base is not None and loaded_candidate is not None
        assert loaded_base[0].snapshot_id == base.snapshot_id
        assert loaded_candidate[0].snapshot_id == cand.snapshot_id
        assert loaded_base[1] != loaded_candidate[1]


# ------------------------------------------------------------------ #
# 4. retry after a prior attempt never serves the old attempt's map
# ------------------------------------------------------------------ #


def test_retry_does_not_return_a_prior_attempts_map(
    store: RepositoryMapStore, private: Path, enabled_config: RepositoryMapConfig, tmp_path: Path
) -> None:
    service = RepositoryMapJobs(store, extractor=_fake_extractor([]))
    repo = tmp_path / "repo"
    _write(repo, "pkg/a.py", "def alpha(): pass\n")
    _write(repo, "pkg/b.py", "def run(): pass\n")

    first = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )
    assert first.status == "ready"
    assert store.get(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) is not None

    _write(repo, "pkg/b.py", "def run(): return alpha()\n")
    second = service.request_base(
        JOB, 2, 2, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )
    assert second.status == "ready"
    assert second.snapshot_id != first.snapshot_id
    assert store.get(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) is None
    current = store.get(WORKSPACE, REPO_ID, JOB, 2, "base", lease_generation=2)
    assert current is not None
    assert current[0].attempt == 2
    assert current[0].snapshot_id == second.snapshot_id


# ------------------------------------------------------------------ #
# 5. unavailable indexer: dispatch proceeds, verdicts unchanged
# ------------------------------------------------------------------ #


def test_unavailable_indexer_does_not_change_dispatch_or_gates(
    tmp_path: Path, fake_exe: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch, fake_exe)

    def unavailable(*_a: Any, **_k: Any) -> bytes:
        raise RepositoryMapUnavailable("extractor unavailable")

    monkeypatch.setattr(jobs_mod, "extract_raw", unavailable)
    orders: list[str] = []
    events: list[str] = []

    def runner(*args: Any, **_kwargs: Any) -> ExternalAgentReport:
        orders.append(str(args[2]))
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        heartbeat_interval_s=0.0,
        audit_sink=lambda event, _payload: events.append(event),
    )
    try:
        job = ops.submit("Add x", "task", str(tmp_path / "repo"))
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.AWAITING_HUMAN
        assert done.gate == "PASS"
        assert done.report_id
    finally:
        ops.close()

    assert orders and all("REPOSITORY MAP" not in order for order in orders)
    assert "repository_map_context_absent" in events
    db, graphs = store_paths(tmp_path / "jobs.db")
    with RepositoryMapStore(db, graphs) as check:
        assert (
            check.status(
                WORKSPACE, repo_id_for(tmp_path / "repo"), job.job_id, done.attempts, "base"
            )
            == "unavailable"
        )


# ------------------------------------------------------------------ #
# 5b. candidate hook runs after the frozen report, before worktree cleanup
# ------------------------------------------------------------------ #


def test_candidate_hook_publishes_and_references_the_frozen_file_set(
    tmp_path: Path, fake_exe: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo, {"pkg/a.py": "def alpha(): pass\n", "pkg/b.py": "def run(): pass\n"})
    worktree = tmp_path / "worktree"
    _write(worktree, "pkg/a.py", "def alpha(): pass\n")
    _write(worktree, "pkg/b.py", "def run(): return alpha()\n")
    calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(jobs_mod, "extract_raw", _fake_extractor(calls))
    _enable(monkeypatch, fake_exe)

    def runner(*_args: Any, **_kwargs: Any) -> ExternalAgentReport:
        return _report(worktree=str(worktree), changed=("pkg/b.py",))

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        heartbeat_interval_s=0.0,
    )
    try:
        job = ops.submit("Add x", "task", str(repo))
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.AWAITING_HUMAN, done.failure_detail
    finally:
        ops.close()

    shutil.rmtree(worktree)
    db, graphs = store_paths(tmp_path / "jobs.db")
    with RepositoryMapStore(db, graphs) as reopened:
        base = reopened.get(
            WORKSPACE,
            repo_id_for(repo),
            job.job_id,
            done.attempts,
            "base",
            lease_generation=done.lease_gen,
        )
        candidate = reopened.get(
            WORKSPACE,
            repo_id_for(repo),
            job.job_id,
            done.attempts,
            "candidate",
            lease_generation=done.lease_gen,
        )
        assert base is not None and candidate is not None
        assert base[1] != candidate[1]
        assert candidate[0].snapshot_id != base[0].snapshot_id

    evidence = EvidenceStore(str(tmp_path / "evidence.db"))
    try:
        report = evidence.load(map_evidence_report_id(job.job_id, done.attempts, "candidate"))
        assert report is not None
        assert any(
            caveat.startswith("repository-map:candidate:") and candidate[0].snapshot_id in caveat
            for caveat in report.caveats
        )
    finally:
        evidence.close()


# ------------------------------------------------------------------ #
# 6. frozen candidate that cannot be reconstructed is honestly unavailable
# ------------------------------------------------------------------ #


def test_unreconstructible_candidate_never_indexes_a_live_worktree(
    store: RepositoryMapStore, private: Path, enabled_config: RepositoryMapConfig, tmp_path: Path
) -> None:
    calls: list[tuple[Path, Path]] = []
    service = RepositoryMapJobs(store, extractor=_fake_extractor(calls))
    worktree = tmp_path / "worktree"
    _write(worktree, "pkg/a.py", "def alpha(): pass\n")
    frozen = stage_snapshot(worktree, tmp_path / "frozen", TRACKED)

    (worktree / "pkg/a.py").unlink()
    result = service.request_candidate(
        JOB,
        1,
        1,
        WORKSPACE,
        REPO_ID,
        worktree,
        TRACKED,
        enabled_config,
        scratch_root_for(private),
        frozen_digest=frozen,
    )
    assert result.status == "unavailable"
    assert calls == []
    assert store.get(WORKSPACE, REPO_ID, JOB, 1, "candidate", lease_generation=1) is None


# ------------------------------------------------------------------ #
# 7. bounded, source-linked summary with no paths, argv or raw bytes
# ------------------------------------------------------------------ #


def test_summary_is_bounded_and_source_linked_only(
    store: RepositoryMapStore, private: Path, enabled_config: RepositoryMapConfig, tmp_path: Path
) -> None:
    service = RepositoryMapJobs(store, extractor=_fake_extractor([]))
    repo = tmp_path / "repo"
    tracked = tuple(f"pkg/mod{i}.py" for i in range(60))
    for name in tracked:
        _write(repo, name, f"def fn_{Path(name).stem}(): pass\n")

    result = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, tracked, enabled_config, scratch_root_for(private)
    )
    assert result.status == "ready"
    summary = service.summary(WORKSPACE, REPO_ID, JOB, 1, 1, kind="base", config=enabled_config)
    assert summary
    assert len(summary) <= MAX_SUMMARY_CHARS
    assert "pkg/mod0.py" in summary
    assert result.snapshot_id[:16] in summary
    for token in (RAW_SENTINEL, "--out", "graphify.exe", str(tmp_path), str(repo)):
        assert token not in summary

    order = WorkOrder(title="t", task="x", repo=str(repo))
    base_rendered = render_work_order(order)
    with_context = render_work_order(order, map_context=summary)
    assert "REPOSITORY MAP" in with_context
    assert len(with_context) - len(base_rendered) <= MAX_SUMMARY_CHARS + 120


# ------------------------------------------------------------------ #
# 8. control characters in a stored path never become work-order lines
# ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    "crafted_path",
    ["pkg/a.py\n- injected: secret", "pkg/a.py\r- injected: secret"],
)
def test_summary_rejects_control_characters_in_paths(
    store: RepositoryMapStore,
    enabled_config: RepositoryMapConfig,
    crafted_path: str,
) -> None:
    payload = {
        "graph": {"schema_version": 1, "graphify_version": PINNED_VERSION},
        "nodes": [
            {
                "id": "raw-node",
                "label": "safe",
                "file_type": "code",
                "source_file": crafted_path,
                "source_location": "L1",
            }
        ],
        "links": [],
    }
    normalized = normalize_graph(payload)
    snapshot = RepositoryMapSnapshot(
        snapshot_id="e" * 32,
        workspace_id=WORKSPACE,
        repo_id=REPO_ID,
        job_id=JOB,
        attempt=1,
        lease_generation=1,
        kind="base",
        source_digest="f" * 64,
        extractor_version=PINNED_VERSION,
        schema_version=1,
        include_policy_hash="d" * 64,
        node_count=len(normalized["nodes"]),
        edge_count=0,
        created_at="2026-11-29T12:00:00+00:00",
        status="building",
    )
    store.publish(
        snapshot, normalized, json.dumps(payload).encode("utf-8"), max_graph_bytes=8 * 1024 * 1024
    )

    service = RepositoryMapJobs(store)
    summary = service.summary(WORKSPACE, REPO_ID, JOB, 1, 1, config=enabled_config)
    assert summary.startswith("snapshot ")
    assert crafted_path not in summary
    assert "- injected" not in summary
    assert "\n" not in summary and "\r" not in summary


# ------------------------------------------------------------------ #
# 9. the ambient allowlist redirects every key it keeps into scratch
# ------------------------------------------------------------------ #


def test_scrubbed_env_redirects_windows_appdata_into_scratch_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled_config: RepositoryMapConfig
) -> None:
    monkeypatch.setenv("APPDATA", "C:\\private\\roaming")
    monkeypatch.setenv("LOCALAPPDATA", "C:\\private\\local")

    env = _scrubbed_env(enabled_config, tmp_path / "scratch")

    assert env["APPDATA"] == str(tmp_path / "scratch" / "home")
    assert env["LOCALAPPDATA"] == str(tmp_path / "scratch" / "home")


# ------------------------------------------------------------------ #
# 10. study fixes: rebuild replay, summary ranking and the configured cap
# ------------------------------------------------------------------ #


def test_rebuild_for_the_same_attempt_returns_the_existing_map(
    store: RepositoryMapStore, private: Path, enabled_config: RepositoryMapConfig, tmp_path: Path
) -> None:
    """A second request for the same attempt must not lose the first map (study 4.1)."""
    service = RepositoryMapJobs(store, extractor=_fake_extractor([]))
    repo = tmp_path / "repo"
    _write(repo, "pkg/a.py", "def alpha(): pass\n")

    first = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )
    rebuilt = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )

    assert first.status == "ready"
    assert rebuilt.status == "ready"
    assert rebuilt.snapshot_id == first.snapshot_id
    assert rebuilt.reason == ""
    assert store.status(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) == "ready"
    assert store.get(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) is not None


def test_a_refused_rebuild_never_marks_a_ready_map_failed(
    store: RepositoryMapStore,
    private: Path,
    enabled_config: RepositoryMapConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A storage refusal must not downgrade the durable map that already exists."""
    service = RepositoryMapJobs(store, extractor=_fake_extractor([]))
    repo = tmp_path / "repo"
    _write(repo, "pkg/a.py", "def alpha(): pass\n")
    first = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )
    assert first.status == "ready"

    def refuse(*_args: Any, **_kwargs: Any) -> RepositoryMapSnapshot:
        raise RepositoryMapStoreError("idempotency key fingerprint conflict")

    monkeypatch.setattr(store, "publish", refuse)
    refused = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, enabled_config, scratch_root_for(private)
    )

    assert refused.status == "ready"
    assert refused.snapshot_id == first.snapshot_id
    assert store.status(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) == "ready"
    assert store.get(WORKSPACE, REPO_ID, JOB, 1, "base", lease_generation=1) is not None


def _labelled_extractor(nodes: list[tuple[str, str]]) -> Callable[..., bytes]:
    """Extractor returning one node per (path, label); no edges."""

    def extract(_config: RepositoryMapConfig, _snapshot: Path, _scratch: Path) -> bytes:
        payload = {
            "graph": {"schema_version": 1, "graphify_version": PINNED_VERSION},
            "nodes": [
                {
                    "id": path,
                    "label": label,
                    "file_type": "code",
                    "source_file": path,
                    "source_location": "L1",
                }
                for path, label in nodes
            ],
            "links": [],
        }
        return json.dumps(payload, sort_keys=True).encode("utf-8")

    return extract


@pytest.mark.parametrize(
    "query",
    ["target_symbol", "Please inspect target_symbol.", "Please inspect `target_symbol`."],
)
def test_summary_ranks_exact_matches_before_path_order(
    store: RepositoryMapStore,
    private: Path,
    enabled_config: RepositoryMapConfig,
    tmp_path: Path,
    query: str,
) -> None:
    """One file must not monopolize the eight summary slots (study 4.2)."""
    repo = tmp_path / "repo"
    nodes = [(f"aaa/mod{index}.py", f"ordinary_{index}") for index in range(10)]
    nodes.append(("zzz/target.py", "target_symbol"))
    for path, _label in nodes:
        _write(repo, path, "x = 1\n")
    service = RepositoryMapJobs(store, extractor=_labelled_extractor(nodes))
    result = service.request_base(
        JOB,
        1,
        1,
        WORKSPACE,
        REPO_ID,
        repo,
        tuple(path for path, _ in nodes),
        enabled_config,
        scratch_root_for(private),
    )
    assert result.status == "ready"

    unranked = service.summary(WORKSPACE, REPO_ID, JOB, 1, 1, kind="base", config=enabled_config)
    assert "zzz/target.py" not in unranked

    ranked = service.summary(
        WORKSPACE, REPO_ID, JOB, 1, 1, kind="base", config=enabled_config, query=query
    )
    assert ranked.splitlines()[1] == "node target_symbol @ zzz/target.py:1"
    assert len(ranked) <= MAX_SUMMARY_CHARS

    plain = service.summary(
        WORKSPACE, REPO_ID, JOB, 1, 1, kind="base", config=enabled_config, query="no_such_symbol"
    )
    node_lines = [line for line in plain.splitlines() if line.startswith("node ")]
    assert node_lines == [
        f"node ordinary_{index} @ aaa/mod{index}.py:1" for index in range(MAX_SUMMARY_NODES)
    ]


def test_summary_tokens_preserve_paths_and_hyphenated_symbols() -> None:
    assert jobs_mod._summary_tokens("Inspect pkg/mod.py and target-symbol.") == frozenset(
        {"inspect", "pkg/mod.py", "and", "target-symbol"}
    )


def test_summary_honours_the_configured_graph_cap(
    store: RepositoryMapStore,
    private: Path,
    fake_exe: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raised FORGE_REPO_MAP_MAX_GRAPH_BYTES must reach the summary read (study 4.4)."""
    raised = MAX_GRAPH_BYTES * 2
    config = RepositoryMapConfig(enabled=True, executable=str(fake_exe), max_graph_bytes=raised)
    service = RepositoryMapJobs(store, extractor=_fake_extractor([]))
    repo = tmp_path / "repo"
    _write(repo, "pkg/a.py", "def alpha(): pass\n")
    result = service.request_base(
        JOB, 1, 1, WORKSPACE, REPO_ID, repo, TRACKED, config, scratch_root_for(private)
    )
    assert result.status == "ready"

    real = normalize_graph
    seen: list[dict[str, Any]] = []

    def spy(payload: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return real(payload, **kwargs)

    monkeypatch.setattr(jobs_mod, "normalize_graph", spy)
    summary = service.summary(WORKSPACE, REPO_ID, JOB, 1, 1, kind="base", config=config)
    assert summary
    assert seen and seen[-1]["max_bytes"] == raised
