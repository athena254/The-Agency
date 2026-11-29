"""Phase 5.1 contract: authorized, owner-scoped Forge repository-map reads.

Synthetic snapshots only: no extractor process, no network and no real repo.
Every case goes through the HTTP boundary so auth, fencing, caps and leakage are
verified together. The graph bytes contain a sentinel that must never appear in
a response.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import PilotError
from agency.forge.orchestration import ForgeJob
from agency.forge.repository_map import normalize_graph
from agency.forge.repository_map_config import RepositoryMapConfig
from agency.forge.repository_map_jobs import (
    FORGE_WORKSPACE_ID,
    RepositoryMapJobs,
    map_scope_for,
    scratch_root_for,
    store_paths,
)
from agency.forge.repository_map_store import (
    MAX_GRAPH_BYTES,
    RepositoryMapSnapshot,
    RepositoryMapStore,
)
from agency.prototype import forge_records_api as records
from agency.prototype import repository_map_view as map_view
from agency.prototype.forge_api import ForgeGateway, ForgeJobRequest
from agency.prototype.pilot import pilot_error_response

TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"
CSRF = "synthetic-csrf-token"
EXTRACTOR_VERSION = "0.9.123"
RAW_SENTINEL = "RAW_GRAPH_SENTINEL_DO_NOT_EXPOSE"
ERROR_KEYS = {
    "error",
    "code",
    "request_id",
    "task_id",
    "uncertain",
    "retryable",
}
RESPONSE_KEYS = {
    "job_id",
    "attempt",
    "view",
    "status",
    "reason",
    "snapshot",
    "results",
    "edges",
    "truncated",
}
SNAPSHOT_KEYS = {
    "snapshot_id",
    "kind",
    "git_commit",
    "source_digest",
    "extractor_version",
    "schema_version",
    "node_count",
    "edge_count",
    "created_at",
}
ATTEMPT_KEYS = {
    "job_id",
    "attempt",
    "state",
    "stage",
    "stage_label",
    "worker",
    "candidate_sha",
    "evidence_id",
    "result_ref",
    "outcome",
    "worktree_ref",
    "timeline",
    "checks",
    "caveats",
}
ROUTE = "/api/pilot/forge/jobs/{job}/attempts/{attempt}/repository-map"


def _scope(repo: str | Path) -> tuple[str, str]:
    """The identity shared by the production producer and the owner-facing API."""
    return map_scope_for(repo)


def _auth(token: str = TOKEN, owner: str = "owner") -> OwnerAuthenticator:
    return OwnerAuthenticator(
        owner_id=owner,
        subject_id="subject" if owner == "owner" else "subject-other",
        bearer_secret=SecretStr(token),
    )


class Harness:
    def __init__(
        self,
        client: AsyncClient,
        app: FastAPI,
        gateway: ForgeGateway,
        db: Path,
        repo: Path,
    ) -> None:
        self.client = client
        self.app = app
        self.gateway = gateway
        self.db = db
        self.repo = repo

    def url(self, job_id: str, attempt: int = 1) -> str:
        return ROUTE.format(job=job_id, attempt=attempt)

    def store(self) -> RepositoryMapStore:
        return self.gateway.repository_map()


def _build_app(db: Path, repo: Path, *, enabled: bool = True) -> tuple[FastAPI, ForgeGateway]:
    gateway = ForgeGateway(db, repo)
    app = FastAPI()
    app.state.pilot = None
    app.state.owner_authenticator = _auth()
    app.state.csrf_token = CSRF
    app.state.forge_db = db
    app.state.forge_repo = repo
    app.state.forge_gateway = gateway
    app.state.forge_repository_map_enabled = enabled
    app.include_router(records.router)
    app.add_exception_handler(PilotError, lambda _request, exc: pilot_error_response(exc))
    return app, gateway


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[Harness]:
    db = tmp_path / "forge_jobs.db"
    app, gateway = _build_app(db, tmp_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {TOKEN}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        yield Harness(client, app, gateway, db, tmp_path)
    gateway.close()


def _payload(size: int = 4) -> dict[str, Any]:
    nodes = [
        {
            "id": f"node-{index}",
            "label": f"symbol{index}",
            "file_type": "code",
            "source_file": f"pkg/mod{index}.py",
            "source_location": f"L{index + 1}",
        }
        for index in range(size)
    ]
    links = [
        {
            "source": f"node-{index}",
            "target": f"node-{index + 1}",
            "relation": "calls",
            "confidence": "EXTRACTED",
        }
        for index in range(size - 1)
    ]
    return {
        "graph": {"schema_version": 1, "graphify_version": EXTRACTOR_VERSION},
        "nodes": nodes,
        "links": links,
    }


def _raw(payload: dict[str, Any]) -> bytes:
    # Valid extractor-shaped JSON with a private upstream field that the
    # normalizer drops; it must never reach a browser response.
    body = {**payload, "upstream_private_note": RAW_SENTINEL}
    return json.dumps(body, sort_keys=True).encode("utf-8")


def _snapshot(
    job_id: str,
    attempt: int,
    kind: str,
    repo: str | Path,
    *,
    size: int = 4,
    **overrides: Any,
) -> RepositoryMapSnapshot:
    workspace_id, repo_id = _scope(repo)
    values: dict[str, Any] = {
        "snapshot_id": ("a" if kind == "base" else "b") * 32,
        "workspace_id": workspace_id,
        "repo_id": repo_id,
        "job_id": job_id,
        "attempt": attempt,
        "lease_generation": 1,
        "kind": kind,
        "git_commit": "git-commit-123",
        "source_digest": "c" * 64,
        "extractor_version": EXTRACTOR_VERSION,
        "schema_version": 1,
        "include_policy_hash": "d" * 64,
        "node_count": size,
        "edge_count": max(size - 1, 0),
        "created_at": "2026-11-29T12:00:00+00:00",
        "provenance": ("forge:repository-map", "synthetic-fixture"),
        "status": "building",
    }
    values.update(overrides)
    return RepositoryMapSnapshot(**values)


async def _seed(harness: Harness, request_id: str = "job-map") -> tuple[str, ForgeJob]:
    payload = ForgeJobRequest(
        request_id=request_id,
        title="Add tested login guard",
        task="Add one tested line.",
        language="python",
        acceptance=["tests pass"],
        test_paths=["tests/test_login.py"],
    )
    view, _ = harness.gateway.submit(
        request_id=request_id, fingerprint=f"f{request_id}", payload=payload
    )
    job_id = str(view["job_id"])
    # Claim from the raw record: the safe `get` projection strips `repo`, and a
    # claim with that stripped record would erase the map's repository scope.
    stored = harness.gateway.raw_job(job_id)
    claimed = harness.gateway._ops._claim_job(stored)
    assert claimed is not None
    return job_id, harness.gateway.raw_job(job_id)


def _forge_document(harness: Harness, job_id: str, **fields: Any) -> None:
    """Create an inconsistent stored record to exercise defense-in-depth checks."""
    store = harness.store()
    row = store._conn.execute(
        "SELECT idempotency_key, document FROM forge_repository_map_snapshots WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    assert row is not None
    document = json.loads(str(row[1]))
    document.update(fields)
    store._conn.execute(
        "UPDATE forge_repository_map_snapshots SET document = ? WHERE idempotency_key = ?",
        (json.dumps(document, sort_keys=True), str(row[0])),
    )
    store._conn.commit()


def _publish(
    harness: Harness,
    job: ForgeJob,
    kind: str,
    *,
    size: int = 4,
    snapshot: RepositoryMapSnapshot | None = None,
    payload: dict[str, Any] | None = None,
) -> RepositoryMapSnapshot:
    body = payload if payload is not None else _payload(size)
    normalized = normalize_graph(body, pinned_version=EXTRACTOR_VERSION)
    record = snapshot or _snapshot(job.job_id, job.attempts, kind, harness.repo, size=size)
    harness.store().publish(record, normalized, _raw(body), max_graph_bytes=MAX_GRAPH_BYTES)
    return record


def _assert_no_leak(text: str, repo: Path) -> None:
    assert RAW_SENTINEL not in text
    assert str(repo) not in text
    assert "graphify extract" not in text
    assert "graph.json" not in text


# --------------------------------------------------------------------------- #
# happy path
# --------------------------------------------------------------------------- #


async def test_owner_reads_seeded_ready_base_and_candidate(api: Harness) -> None:
    job_id, job = await _seed(api)
    for kind in ("base", "candidate"):
        _publish(api, job, kind)

    for kind in ("base", "candidate"):
        response = await api.client.get(api.url(job_id), params={"view": kind})
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == RESPONSE_KEYS
        assert body["job_id"] == job_id
        assert body["attempt"] == 1
        assert body["view"] == kind
        assert body["status"] == "ready" and body["reason"] is None
        assert set(body["snapshot"]) == SNAPSHOT_KEYS
        assert body["snapshot"]["kind"] == kind
        assert body["snapshot"]["snapshot_id"] == ("a" if kind == "base" else "b") * 32
        assert body["snapshot"]["git_commit"] == "git-commit-123"
        assert body["snapshot"]["node_count"] == 4
        assert body["snapshot"]["edge_count"] == 3
        assert body["snapshot"]["schema_version"] == 1
        assert body["snapshot"]["created_at"] == "2026-11-29T12:00:00+00:00"
        assert {row["label"] for row in body["results"]} == {
            "symbol0",
            "symbol1",
            "symbol2",
            "symbol3",
        }
        assert all(set(row) == {"id", "label", "kind", "path", "line"} for row in body["results"])
        assert all(row["path"] == f"pkg/mod{index}.py" for index, row in enumerate(body["results"]))
        assert all(
            set(row) == {"source", "target", "relation", "confidence"} for row in body["edges"]
        )
        assert all(row["confidence"] == "extracted" for row in body["edges"])
        assert body["truncated"] is False
        _assert_no_leak(response.text, api.repo)


# --------------------------------------------------------------------------- #
# producer/consumer seam: production publication must be readable here
# --------------------------------------------------------------------------- #


def test_gateway_store_uses_production_paths(api: Harness) -> None:
    db, graphs = store_paths(api.db)
    assert api.store()._db_path == db
    assert api.store()._graph_dir == graphs
    workspace, repo_id = _scope(api.repo)
    assert workspace == FORGE_WORKSPACE_ID
    assert repo_id.startswith("repo-") and len(repo_id) == 21


def _extractor_with_trailer(payload: dict[str, Any]) -> Callable[..., bytes]:
    """Synthetic extractor output: valid JSON followed by private upstream bytes."""

    def extract(_config: RepositoryMapConfig, _snapshot: Path, _scratch: Path) -> bytes:
        return _raw(payload) + b"\n" + RAW_SENTINEL.encode("utf-8")

    return extract


def _set_job_attempt(api: Harness, job_id: str, attempts: int, lease_gen: int) -> None:
    """Synthetic retry record: the route reads the stored document, not columns."""
    conn = api.gateway._ops._conn
    row = conn.execute("SELECT document FROM forge_jobs WHERE job_id = ?", (job_id,)).fetchone()
    assert row is not None
    document = json.loads(str(row[0]))
    document.update({"attempts": attempts, "lease_gen": lease_gen})
    conn.execute(
        "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
        (json.dumps(document, sort_keys=True), job_id),
    )
    conn.commit()


async def test_trailing_extractor_bytes_are_tolerated(api: Harness) -> None:
    """The consumer must raw-decode exactly as the producer does."""
    job_id, job = await _seed(api)
    payload = _payload()
    raw = _raw(payload) + b"\n" + RAW_SENTINEL.encode("utf-8")
    normalized = normalize_graph(payload, pinned_version=EXTRACTOR_VERSION)
    api.store().publish(
        _snapshot(job.job_id, job.attempts, "base", api.repo),
        normalized,
        raw,
        max_graph_bytes=MAX_GRAPH_BYTES,
    )

    response = await api.client.get(api.url(job_id), params={"view": "base"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready" and body["reason"] is None
    assert len(body["results"]) == 4
    _assert_no_leak(response.text, api.repo)


async def test_production_hook_publication_is_readable_through_the_real_app(api: Harness) -> None:
    """One synthetic publish by the jobs helper, then a real HTTP map read."""
    job_id, job = await _seed(api)
    payload = _payload()
    tracked = ("pkg/a.py",)
    source = api.repo / tracked[0]
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def alpha(): pass\n", encoding="utf-8")
    executable = api.db.parent / "graphify.exe"
    executable.write_text("stub", encoding="utf-8")
    config = RepositoryMapConfig(enabled=True, executable=str(executable))
    workspace, repo_id = _scope(api.repo)
    service = RepositoryMapJobs(api.store(), extractor=_extractor_with_trailer(payload))

    first = service.request_base(
        job_id,
        job.attempts,
        job.lease_gen,
        workspace,
        repo_id,
        api.repo,
        tracked,
        config,
        scratch_root_for(api.db),
    )
    assert first.status == "ready"
    ready = await api.client.get(api.url(job_id, job.attempts), params={"view": "base"})
    assert ready.status_code == 200, ready.text
    assert ready.json()["status"] == "ready"
    assert ready.json()["snapshot"]["snapshot_id"] == first.snapshot_id
    _assert_no_leak(ready.text, api.repo)

    # A second attempt fences out the first; the API never serves stale bytes.
    second_attempt, second_lease = job.attempts + 1, job.lease_gen + 1
    _set_job_attempt(api, job_id, second_attempt, second_lease)
    second = service.request_base(
        job_id,
        second_attempt,
        second_lease,
        workspace,
        repo_id,
        api.repo,
        tracked,
        config,
        scratch_root_for(api.db),
    )
    assert second.status == "ready"
    current = await api.client.get(api.url(job_id, second_attempt), params={"view": "base"})
    assert current.status_code == 200, current.text
    assert current.json()["status"] == "ready"
    assert current.json()["snapshot"]["snapshot_id"] == second.snapshot_id
    stale = await api.client.get(api.url(job_id, job.attempts), params={"view": "base"})
    assert stale.status_code == 200, stale.text
    assert stale.json()["status"] == "unavailable"
    assert stale.json()["snapshot"] is None
    assert stale.json()["results"] == [] and stale.json()["edges"] == []
    _assert_no_leak(stale.text, api.repo)


# --------------------------------------------------------------------------- #
# authorization and scope isolation
# --------------------------------------------------------------------------- #


async def test_foreign_origin_and_unauthenticated_reads_are_bounded(api: Harness) -> None:
    job_id, _job = await _seed(api)
    url = api.url(job_id) + "?view=base"

    api.client.headers.pop("Authorization")
    denied = await api.client.get(url)
    assert denied.status_code == 401
    assert set(denied.json()) == ERROR_KEYS
    assert denied.json()["code"] == "unauthorized"

    api.client.headers["Authorization"] = f"Bearer {TOKEN}"
    foreign = await api.client.get(url, headers={"Origin": "http://evil.invalid"})
    assert foreign.status_code == 403
    assert set(foreign.json()) == ERROR_KEYS
    assert foreign.json()["code"] == "forbidden"
    _assert_no_leak(foreign.text, api.repo)


async def test_owner_identity_is_not_a_store_workspace(api: Harness) -> None:
    """Maps are bound to Forge, not to the caller's owner id; auth stays at the route."""
    job_id, job = await _seed(api)
    _publish(api, job, "base")

    api.app.state.owner_authenticator = _auth(OTHER_TOKEN, "other-owner")
    api.client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    response = await api.client.get(api.url(job_id), params={"view": "base"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["snapshot"] is not None
    _assert_no_leak(response.text, api.repo)

    # A caller's owner id is never accepted as a substitute workspace scope.
    _forge_document(api, job_id, workspace_id="other-owner")
    forged = await api.client.get(api.url(job_id), params={"view": "base"})
    assert forged.status_code == 403, forged.text
    assert set(forged.json()) == ERROR_KEYS
    assert forged.json()["code"] == "forbidden"
    _assert_no_leak(forged.text, api.repo)


async def test_forged_cross_workspace_snapshot_is_403_without_data(api: Harness) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")
    _forge_document(api, job_id, workspace_id="other-workspace")

    response = await api.client.get(api.url(job_id), params={"view": "base"})
    assert response.status_code == 403, response.text
    assert set(response.json()) == ERROR_KEYS
    assert response.json()["code"] == "forbidden"
    _assert_no_leak(response.text, api.repo)


async def test_forged_mismatched_repo_and_attempt_are_404_without_data(api: Harness) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")
    _forge_document(api, job_id, repo_id="f" * 32)

    response = await api.client.get(api.url(job_id), params={"view": "base"})
    assert response.status_code == 404, response.text
    assert set(response.json()) == ERROR_KEYS
    assert response.json()["code"] == "not_found"
    _assert_no_leak(response.text, api.repo)

    _publish(api, job, "candidate")
    future = await api.client.get(api.url(job_id, 2), params={"view": "candidate"})
    assert future.status_code == 404
    assert set(future.json()) == ERROR_KEYS
    _assert_no_leak(future.text, api.repo)


# --------------------------------------------------------------------------- #
# caps, filtering and malformed inputs
# --------------------------------------------------------------------------- #


async def test_query_node_and_depth_caps_are_enforced_before_output(api: Harness) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base", size=60)

    searched = await api.client.get(api.url(job_id), params={"view": "base", "query": "symbol"})
    assert searched.status_code == 200, searched.text
    body = searched.json()
    assert body["truncated"] is True
    assert 0 < len(body["results"]) <= 40
    assert len(body["edges"]) <= 96
    assert all("symbol" in row["label"] for row in body["results"])
    _assert_no_leak(searched.text, api.repo)

    opaque = body["results"][0]["id"]
    focused = await api.client.get(
        api.url(job_id), params={"view": "base", "node": opaque, "depth": 3}
    )
    assert focused.status_code == 200, focused.text
    neighborhood = focused.json()
    assert neighborhood["status"] == "ready"
    assert 0 < len(neighborhood["results"]) <= 40
    assert len(neighborhood["edges"]) <= 96
    assert opaque in {row["id"] for row in neighborhood["results"]}
    _assert_no_leak(focused.text, api.repo)


@pytest.mark.parametrize(
    "params",
    [
        {"view": "other"},
        {},
        {"view": "base", "query": "x" * 121},
        {"view": "base", "node": "../etc/passwd"},
        {"view": "base", "depth": "0"},
        {"view": "base", "depth": "4"},
        {"view": "base", "depth": "x"},
    ],
)
async def test_bad_view_query_node_and_depth_are_bounded(
    api: Harness, params: dict[str, str]
) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")

    response = await api.client.get(api.url(job_id), params=params)
    assert response.status_code == 422, response.text
    assert set(response.json()) == ERROR_KEYS
    assert response.json()["code"] == "invalid_request"
    _assert_no_leak(response.text, api.repo)


async def test_duplicate_and_malformed_query_parameters_are_bounded(api: Harness) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")

    duplicate = await api.client.get(api.url(job_id) + "?view=base&view=candidate")
    assert duplicate.status_code == 422
    assert duplicate.json()["code"] == "invalid_request"

    for bad in ("job with spaces", "bad/id", "../escape", "%00", "x" * 129):
        response = await api.client.get(api.url(bad), params={"view": "base"})
        assert response.status_code in (404, 422), (bad, response.text)
        body = response.json()
        assert set(body) == ERROR_KEYS or set(body) == {"detail"}
        _assert_no_leak(response.text, api.repo)

        for attempt in ("x", "0", "999"):
            url = api.url(job_id, 0).replace("/0", f"/{attempt}")
            response = await api.client.get(url, params={"view": "base"})
            assert response.status_code == 404, (attempt, response.text)
            assert set(response.json()) == ERROR_KEYS


# --------------------------------------------------------------------------- #
# honest availability states
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "state,expected",
    [
        ("missing", "unavailable"),
        ("building", "building"),
        ("failed", "failed"),
        ("corrupt", "unavailable"),
    ],
)
async def test_non_ready_graphs_are_honest_and_never_leak(
    api: Harness, state: str, expected: str
) -> None:
    job_id, job = await _seed(api)
    scope = (*_scope(api.repo), job.job_id, job.attempts, "base")
    if state == "building":
        api.store().set_status(*scope, "building", lease_generation=1)
    if state in ("failed", "corrupt"):
        _publish(api, job, "base")
    if state == "failed":
        api.store().set_status(*scope, "failed", lease_generation=1)
    if state == "corrupt":
        row = (
            api.store()
            ._conn.execute(
                "SELECT graph_file FROM forge_repository_map_snapshots"
                " WHERE job_id = ? AND kind = ?",
                (job.job_id, "base"),
            )
            .fetchone()
        )
        assert row is not None
        (api.db.parent / "repository_map_graphs" / str(row[0])).unlink()

    response = await api.client.get(api.url(job_id), params={"view": "base"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == RESPONSE_KEYS
    assert body["status"] == expected
    assert isinstance(body["reason"], str) and body["reason"]
    assert body["snapshot"] is None
    assert body["results"] == [] and body["edges"] == []
    assert body["truncated"] is False
    _assert_no_leak(response.text, api.repo)


async def test_disabled_and_failing_map_service_are_honest(api: Harness, monkeypatch: Any) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")

    api.app.state.forge_repository_map_enabled = False
    disabled = await api.client.get(api.url(job_id), params={"view": "base"})
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "unavailable"
    assert disabled.json()["snapshot"] is None
    assert disabled.json()["results"] == []

    api.app.state.forge_repository_map_enabled = True

    def explode(self: ForgeGateway) -> RepositoryMapStore:
        raise RuntimeError(f"{RAW_SENTINEL} at {api.repo}")

    monkeypatch.setattr(ForgeGateway, "repository_map", explode)
    broken = await api.client.get(api.url(job_id), params={"view": "base"})
    assert broken.status_code == 200, broken.text
    body = broken.json()
    assert body["status"] == "unavailable"
    assert isinstance(body["reason"], str) and body["reason"]
    assert body["snapshot"] is None and body["results"] == [] and body["edges"] == []
    _assert_no_leak(broken.text, api.repo)


# --------------------------------------------------------------------------- #
# durability and attempt bundle compatibility
# --------------------------------------------------------------------------- #


async def test_saved_graph_survives_gateway_restart(tmp_path: Path) -> None:
    db = tmp_path / "forge_jobs.db"
    first_app, first = _build_app(db, tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=first_app), base_url="http://127.0.0.1"
    ) as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {TOKEN}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        harness = Harness(client, first_app, first, db, tmp_path)
        job_id, job = await _seed(harness, "restart-job")
        published = _publish(harness, job, "base")
    first.close()

    second_app, second = _build_app(db, tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=second_app), base_url="http://127.0.0.1"
    ) as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {TOKEN}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        response = await client.get(ROUTE.format(job=job_id, attempt=1), params={"view": "base"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "ready"
        assert body["snapshot"]["snapshot_id"] == published.snapshot_id
        assert len(body["results"]) == 4
        _assert_no_leak(response.text, tmp_path)
    second.close()


async def test_attempt_bundle_keeps_old_keys_and_gains_only_summary(api: Harness) -> None:
    job_id, job = await _seed(api)
    _publish(api, job, "base")

    response = await api.client.get(f"/api/pilot/forge/jobs/{job_id}/attempts/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert ATTEMPT_KEYS <= set(body)
    assert set(body) - ATTEMPT_KEYS == {"repository_map"}
    summary = body["repository_map"]
    assert set(summary) == {"base", "candidate"}
    assert set(summary["base"]) == {"status", "reason"}
    assert summary["base"]["status"] == "ready" and summary["base"]["reason"] is None
    assert summary["candidate"]["status"] == "unavailable"
    assert isinstance(summary["candidate"]["reason"], str)
    _assert_no_leak(response.text, api.repo)

    api.app.state.forge_repository_map_enabled = False
    legacy = await api.client.get(f"/api/pilot/forge/jobs/{job_id}/attempts/1")
    assert legacy.status_code == 200, legacy.text
    assert set(legacy.json()) == ATTEMPT_KEYS


# --------------------------------------------------------------------------- #
# pure projection unit coverage
# --------------------------------------------------------------------------- #


def test_projection_drops_unsafe_nodes_edges_and_unknown_fields() -> None:
    normalized = {
        "nodes": [
            {"id": "0" * 16, "label": "safe", "kind": "code", "path": "pkg/a.py", "line": 2},
            {
                "id": "1" * 16,
                "label": "absolute",
                "kind": "code",
                "path": "C:\\private\\secret.py",
                "line": 3,
            },
            {
                "id": "2" * 16,
                "label": "traversal",
                "kind": "code",
                "path": "../outside.py",
                "line": 4,
            },
            {"id": "not-opaque", "label": "bad-id", "kind": "code", "path": "pkg/b.py"},
        ],
        "edges": [
            {
                "source": "0" * 16,
                "target": "1" * 16,
                "relation": "calls",
                "confidence": "EXTRACTED",
            },
            {
                "source": "0" * 16,
                "target": "0" * 16,
                "relation": "calls",
                "confidence": "unknown",
            },
        ],
        "upstream_private_note": RAW_SENTINEL,
    }
    view = map_view.project(normalized)
    assert [row["label"] for row in view["results"]] == ["safe"]
    assert view["edges"] == [
        {
            "source": "0" * 16,
            "target": "0" * 16,
            "relation": "calls",
            "confidence": "unknown",
        }
    ]
    assert view["truncated"] is False
    assert RAW_SENTINEL not in json.dumps(view)


def test_snapshot_view_whitelists_only_identity_fields() -> None:
    raw = _snapshot("job-x", 1, "base", "C:\\private\\repo").model_dump()
    raw["credential"] = "SYNTHETIC_KEY"
    identity = map_view.snapshot_view(raw)
    assert set(identity) == SNAPSHOT_KEYS
    assert identity["snapshot_id"] == "a" * 32
    assert identity["node_count"] == 4 and identity["edge_count"] == 3
    assert "credential" not in json.dumps(identity)
    assert "private" not in json.dumps(identity)


@pytest.mark.parametrize(
    "parser,value",
    [
        (map_view.parse_view, "other"),
        (map_view.parse_view, None),
        (map_view.parse_query, "x" * 121),
        (map_view.parse_query, "line\nbreak"),
        (map_view.parse_node, "../escape"),
        (map_view.parse_depth, "0"),
        (map_view.parse_depth, "4"),
        (map_view.parse_depth, " 1 "),
        (map_view.opaque_repo_id, 123),
    ],
)
def test_parsers_reject_unbounded_or_malformed_values(parser: Any, value: Any) -> None:
    with pytest.raises(map_view.MapProjectionError):
        parser(value)
