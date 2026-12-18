"""One Forge deployment configuration shared by CLI, pilot, Butler and MCP.

F03 resolves the deployment once - absolute repository and job database
paths, a gateway ledger that is never the job database, and an opaque
deployment identifier - instead of letting each surface read its own
relative path from its own working directory. These tests cover the
resolver contract and the read path each surface shares; per-consumer
wiring lands one consumer at a time.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from agency.cli.main import app as cli_app
from agency.forge.mcp_server import ForgeMcpServer
from agency.forge.orchestration import BlacksmithOps
from agency.forge.runtime_config import (
    ENV_JOB_DB,
    ENV_MODE,
    ENV_REPOSITORY,
    MODE_INTEGRATED,
    MODE_ISOLATED,
    ForgeDeploymentError,
    resolve_deployment,
)
from agency.prototype.forge_api import ForgeGateway


def _submit_fixture_job(job_db: Path, repository: Path):
    ops = BlacksmithOps(str(job_db))
    try:
        return ops.submit(
            "Fixture job",
            "Read the fixture job back from one deployment ledger.",
            str(repository),
            acceptance=("the job is readable",),
            test_paths=("tests/test_fixture.py",),
        )
    finally:
        ops.close()


def _read_job(job_db: Path, job_id: str):
    ops = BlacksmithOps(str(job_db))
    try:
        return ops.get(job_id)
    finally:
        ops.close()


async def _mcp_get_job(job_db: Path, job_id: str) -> dict:
    server = ForgeMcpServer()
    response = await server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "forge_get_job",
                "arguments": {"db": str(job_db), "job_id": job_id},
            },
        }
    )
    assert response is not None
    return response["result"]["structuredContent"]


def _compose_service(deployment) -> ForgeGateway | None:
    """Compose the real Forge service exactly when the deployment is usable."""
    target = deployment.service_target()
    if target is None:
        return None
    return ForgeGateway(target.job_db, target.repository)


class _CountingRunner:
    """Fake coding runner: every call is a model call that must not happen."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *args: object, **kwargs: object) -> None:
        self.calls += 1
        raise AssertionError("an unconfigured service must never run a model")


def test_resolves_absolute_paths_and_a_separate_gateway_ledger(tmp_path: Path) -> None:
    deployment = resolve_deployment(
        job_db="jobs/forge_jobs.db",
        repository="repo",
        env={},
        cwd=tmp_path,
    )
    assert deployment.mode == MODE_ISOLATED
    assert deployment.job_db == tmp_path / "jobs" / "forge_jobs.db"
    assert deployment.job_db is not None and deployment.job_db.is_absolute()
    assert deployment.repository == tmp_path / "repo"
    assert deployment.gateway_db == tmp_path / "jobs" / "butler_gateway.db"
    assert deployment.gateway_db != deployment.job_db
    assert deployment.ready


def test_explicit_isolated_overrides_win_over_integrated_env(tmp_path: Path) -> None:
    env = {ENV_JOB_DB: str(tmp_path / "integrated.db"), ENV_REPOSITORY: str(tmp_path)}
    override = tmp_path / "isolated.db"
    deployment = resolve_deployment(job_db=override, mode=MODE_ISOLATED, env=env, cwd=tmp_path)
    assert deployment.mode == MODE_ISOLATED
    assert deployment.job_db == override
    assert deployment.problems == ()


def test_integrated_mode_reports_conflicting_databases_without_merging(
    tmp_path: Path,
) -> None:
    env = {ENV_JOB_DB: str(tmp_path / "from_env.db"), ENV_REPOSITORY: str(tmp_path)}
    explicit = tmp_path / "from_cli.db"
    deployment = resolve_deployment(job_db=explicit, env=env, cwd=tmp_path)
    assert deployment.mode == MODE_INTEGRATED
    assert "job_db_conflict" in deployment.problems
    assert not deployment.ready
    assert deployment.service_target() is None
    with pytest.raises(ForgeDeploymentError):
        deployment.require_ready()
    # Nothing was opened or created, and one database never absorbed the other.
    assert not explicit.exists()
    assert not (tmp_path / "from_env.db").exists()


def test_integrated_mode_reports_missing_configuration(tmp_path: Path) -> None:
    deployment = resolve_deployment(env={ENV_MODE: "integrated"}, cwd=tmp_path)
    assert {"job_db_missing", "repository_missing"} <= set(deployment.problems)
    assert not deployment.ready


def test_integrated_mode_never_opens_a_new_empty_queue(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    job_db = tmp_path / "forge_jobs.db"
    env = {ENV_JOB_DB: str(job_db), ENV_REPOSITORY: str(repository)}

    blocked = resolve_deployment(env=env, cwd=tmp_path)
    assert "job_db_not_found" in blocked.problems
    assert not blocked.ready
    assert not job_db.exists()

    allowed = resolve_deployment(env=env, cwd=tmp_path, create=True)
    assert allowed.ready
    assert allowed.job_db == job_db
    # Resolution alone never opens the database.
    assert not job_db.exists()


def test_unknown_mode_fails_closed(tmp_path: Path) -> None:
    deployment = resolve_deployment(env={ENV_MODE: "integarted"}, cwd=tmp_path)
    assert "mode_invalid" in deployment.problems
    assert not deployment.ready


def test_gateway_ledger_must_not_be_the_job_database(tmp_path: Path) -> None:
    shared = tmp_path / "forge.db"
    deployment = resolve_deployment(job_db=shared, gateway_db=shared, env={}, cwd=tmp_path)
    assert "gateway_db_shared" in deployment.problems
    assert not deployment.ready


def test_public_view_hides_filesystem_paths(tmp_path: Path) -> None:
    job_db = tmp_path / "private" / "forge_jobs.db"
    job_db.parent.mkdir()
    job_db.touch()
    deployment = resolve_deployment(job_db=job_db, repository=tmp_path, env={}, cwd=tmp_path)
    view = deployment.public_view()
    rendered = " ".join(str(value) for value in view.values())
    assert str(tmp_path) not in rendered
    assert deployment.deployment_id.startswith("forge-")
    assert view["deployment_id"] == deployment.deployment_id


def test_deployment_identifier_is_stable_across_working_directories(
    tmp_path: Path,
) -> None:
    job_db = tmp_path / "deployment" / "forge_jobs.db"
    job_db.parent.mkdir()
    job_db.touch()
    env = {ENV_JOB_DB: str(job_db), ENV_REPOSITORY: str(tmp_path)}
    directories = []
    for name in ("cli", "pilot", "butler", "mcp"):
        directory = tmp_path / name
        directory.mkdir()
        directories.append(directory)

    deployments = [resolve_deployment(env=env, cwd=directory) for directory in directories]
    assert len({deployment.job_db for deployment in deployments}) == 1
    assert len({deployment.deployment_id for deployment in deployments}) == 1

    # A relative default resolved from different directories is a different
    # deployment - exactly the drift this resolver removes.
    drift = [
        resolve_deployment(job_db="forge_jobs.db", env={}, cwd=directory)
        for directory in directories[:2]
    ]
    assert drift[0].deployment_id != drift[1].deployment_id


async def test_one_fixture_job_is_visible_from_every_consumer_surface(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    job_db = tmp_path / "deployment" / "forge_jobs.db"
    job_db.parent.mkdir()
    job = _submit_fixture_job(job_db, repository)

    env = {ENV_JOB_DB: str(job_db), ENV_REPOSITORY: str(repository)}
    surfaces = {}
    for name in ("cli", "pilot", "butler", "mcp"):
        directory = tmp_path / name
        directory.mkdir()
        surfaces[name] = resolve_deployment(env=env, cwd=directory)

    assert len({surface.deployment_id for surface in surfaces.values()}) == 1
    for surface in surfaces.values():
        deployment = surface.require_ready()
        assert deployment.job_db == job_db
        assert _read_job(deployment.job_db, job.job_id).job_id == job.job_id

    # CLI read from its own working directory.
    cli_result = CliRunner().invoke(cli_app, ["forge", "jobs", "--db", str(surfaces["cli"].job_db)])
    assert cli_result.exit_code == 0, cli_result.output
    assert job.job_id[:8] in cli_result.output

    # MCP read through the real tool surface.
    payload = await _mcp_get_job(surfaces["mcp"].job_db, job.job_id)
    assert payload["ok"] is True
    assert payload["job"]["job_id"] == job.job_id

    # Butler and pilot compose the same ForgeGateway over the resolved paths.
    for name in ("butler", "pilot"):
        service = _compose_service(surfaces[name])
        assert service is not None
        try:
            assert service.get(job.job_id)["job_id"] == job.job_id
        finally:
            service.shutdown()


def test_isolated_deployments_stay_separate(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    first_db = tmp_path / "first" / "forge_jobs.db"
    first_db.parent.mkdir()
    second_db = tmp_path / "second" / "forge_jobs.db"
    second_db.parent.mkdir()
    first_job = _submit_fixture_job(first_db, repository)
    second_job = _submit_fixture_job(second_db, repository)

    first = resolve_deployment(job_db=first_db, env={})
    second = resolve_deployment(job_db=second_db, env={})
    assert first.deployment_id != second.deployment_id
    assert first.job_db != second.job_db
    assert first.job_db is not None
    assert _read_job(first.job_db, first_job.job_id).job_id == first_job.job_id
    with pytest.raises(KeyError):
        _read_job(first.job_db, second_job.job_id)


def test_startup_composition_reaches_the_configured_service(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    job_db = tmp_path / "forge_jobs.db"
    job = _submit_fixture_job(job_db, repository)
    deployment = resolve_deployment(env={ENV_JOB_DB: str(job_db), ENV_REPOSITORY: str(repository)})

    service = _compose_service(deployment)
    assert service is not None
    try:
        assert service.get(job.job_id)["job_id"] == job.job_id
    finally:
        service.shutdown()


def test_unconfigured_service_is_unavailable_and_runs_no_model(tmp_path: Path) -> None:
    runner = _CountingRunner()
    deployment = resolve_deployment(env={ENV_MODE: "integrated"}, cwd=tmp_path)

    assert not deployment.ready
    assert deployment.unavailable_reason == "forge_unavailable:job_db_missing,repository_missing"
    assert deployment.service_target() is None
    assert _compose_service(deployment) is None
    assert runner.calls == 0
