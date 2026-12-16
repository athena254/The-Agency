"""Owner pilot coding HTTP surface and launcher wiring."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.prototype.app import create_app
from tests.test_factory_coding_service import coding_case as coding_case  # noqa: PLC0414
from tests.test_factory_coding_service import make_service as make_coding_service
from tests.test_factory_coding_service import payload as coding_payload
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service as make_plain_service
from tests.test_pilot_launcher import config_file, protect, token_file

concrete = concrete_fixture

_CODING_BODY = {
    "request_id": "coding-disabled",
    "thread_id": "thread",
    "profile_id": "literal-assignment-v1",
    "task": "Set x to integer 2",
}


@pytest.fixture(autouse=True)
def _isolate_llm_max_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    # LLMAdapter.__init__ reads AGENCY_LLM_MAX_TOKENS from the environment; a
    # developer .env value would change the frozen coding dispatch budget.
    monkeypatch.delenv("AGENCY_LLM_MAX_TOKENS", raising=False)


@pytest.fixture
async def plain_api(concrete):
    c = concrete
    service = make_plain_service(c)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr("SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"),
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
    async with (
        app.router.lifespan_context(app),
        c["client"](transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": "Bearer SYNTHETIC_OWNER_TOKEN_32_CHARACTERS",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, c, app


@pytest.fixture
async def coding_api(coding_case):
    c = coding_case
    service = make_coding_service(c)
    auth = OwnerAuthenticator(
        owner_id=c.owner.owner_id,
        subject_id=c.owner.subject_id,
        bearer_secret=SecretStr("SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"),
    )
    app = create_app(pilot=service, authenticator=auth)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": "Bearer SYNTHETIC_OWNER_TOKEN_32_CHARACTERS",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, c, app


# --------------------------------------------------------------------------- #
# Disabled surface
# --------------------------------------------------------------------------- #


async def test_coding_status_reports_not_configured(plain_api) -> None:
    client, _c, _app = plain_api
    response = await client.get("/api/pilot/coding-status")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "available": False,
        "reason": "not_configured",
        "profile_id": None,
    }


async def test_coding_submit_is_disabled_without_executor(plain_api) -> None:
    client, c, _app = plain_api
    response = await client.post("/api/pilot/coding-tasks", json=_CODING_BODY)
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "disabled"
    assert await c["service"]._store.list_tasks(c["owner"]) == []


async def test_coding_receipt_missing_task_is_not_found(plain_api) -> None:
    client, _c, _app = plain_api
    response = await client.get("/api/pilot/coding-tasks/foreign")
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "not_found"


async def test_coding_write_requires_csrf(plain_api) -> None:
    client, c, _app = plain_api
    client.headers.pop("X-Prototype-CSRF")
    response = await client.post("/api/pilot/coding-tasks", json=_CODING_BODY)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "forbidden"
    assert await c["service"]._store.list_tasks(c["owner"]) == []


async def test_coding_submit_rejects_invalid_body(plain_api) -> None:
    client, c, _app = plain_api
    response = await client.post(
        "/api/pilot/coding-tasks",
        json={"request_id": "x", "thread_id": "y", "profile_id": "wrong", "task": "z"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"
    assert await c["service"]._store.list_tasks(c["owner"]) == []


async def test_coding_submit_rejects_oversized_body(plain_api) -> None:
    client, c, _app = plain_api
    body = json.dumps({**_CODING_BODY, "task": "x" * 32769})
    response = await client.post(
        "/api/pilot/coding-tasks",
        content=body.encode("utf-8"),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert await c["service"]._store.list_tasks(c["owner"]) == []


async def test_coding_read_requires_bearer(plain_api) -> None:
    client, c, _app = plain_api
    client.headers.pop("Authorization")
    response = await client.get("/api/pilot/coding-status")
    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthorized"
    assert await c["service"]._store.list_tasks(c["owner"]) == []


# --------------------------------------------------------------------------- #
# Configured surface
# --------------------------------------------------------------------------- #


async def test_coding_status_reports_configured(coding_api) -> None:
    client, _c, _app = coding_api
    response = await client.get("/api/pilot/coding-status")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "available": True,
        "reason": "configured",
        "profile_id": "literal-assignment-v1",
    }


async def test_coding_submit_publishes_receipt_and_diff(coding_api) -> None:
    client, c, app = coding_api
    accepted = await client.post(
        "/api/pilot/coding-tasks", json=coding_payload(c).model_dump(mode="json")
    )
    assert accepted.status_code == 202, accepted.text
    task_id = accepted.json()["task_id"]

    # Synchronise on the real execution task instead of racing a wall-clock
    # polling budget; the HTTP read below still asserts the published state.
    service = app.state.pilot
    assert service is not None and service._execution is not None, "coding task not admitted"
    async with asyncio.timeout(60):
        await asyncio.shield(service._execution)

    read = await client.get(f"/api/pilot/tasks/{task_id}")
    assert read.status_code == 200, read.text
    result = read.json()
    assert result["state"] == "COMPLETED", result
    assert "Patch follows as DATA" in (result["response"] or "")
    assert "+x = 2" in (result["response"] or "")

    receipt = await client.get(f"/api/pilot/coding-tasks/{task_id}")
    assert receipt.status_code == 200, receipt.text
    body = receipt.json()
    assert body["reason"] == "available"
    assert body["execution_state"] == "COMPLETED"
    assert body["receipt"]["objective_status"] == "passed"
    assert body["receipt"]["reason"] == "matched"
    assert body["receipt"]["release_authorized"] is False
    assert body["receipt"]["tests_run"] is False
    assert body["receipt"]["binding"]["profile_id"] == "literal-assignment-v1"
    assert body["receipt"]["binding"]["task_id"] == task_id

    replay = await client.post(
        "/api/pilot/coding-tasks", json=coding_payload(c).model_dump(mode="json")
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["task_id"] == task_id


async def test_coding_submit_rejects_unknown_thread(coding_api) -> None:
    client, c, _app = coding_api
    body = {**coding_payload(c).model_dump(mode="json"), "thread_id": "foreign"}
    response = await client.post("/api/pilot/coding-tasks", json=body)
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "not_found"


# --------------------------------------------------------------------------- #
# Launcher wiring
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _fixture_repo(root: Path, name: str) -> Path:
    repo = root / name
    repo.mkdir()
    (repo / "m.py").write_bytes(b"x = 1\n")
    _git(repo, "init", "-q")
    for key, value in [
        ("user.name", "Synthetic Author"),
        ("user.email", "fixture@example.invalid"),
        ("core.autocrlf", "false"),
        ("core.hooksPath", str(root / f"no-hooks-{name}")),
    ]:
        _git(repo, "config", key, value)
    _git(repo, "add", "m.py")
    _git(repo, "commit", "-qm", "synthetic trusted fixture")
    return repo


@pytest.fixture
def private_dir(tmp_path: Path) -> Path:
    protect(tmp_path)
    return tmp_path


def test_validate_accepts_configured_coding_repo(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    repo = _fixture_repo(private_dir.parent, f"trusted-literal-{private_dir.name}")
    config = config_file(private_dir, coding={"repo": str(repo), "job_timeout_s": 30.0})
    token_file(private_dir)
    settings = launcher.validate(config, private_dir, check=True)
    assert settings.config.coding is not None
    assert settings.coding_synthesized is False
    assert settings.config.coding.repo == str(repo)
    assert settings.config.coding.job_timeout_s == 30.0


def test_validate_rejects_drifted_coding_repo(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    repo = _fixture_repo(private_dir.parent, f"trusted-literal-{private_dir.name}")
    (repo / "m.py").write_bytes(b"x = 2\n")
    config = config_file(private_dir, coding={"repo": str(repo)})
    token_file(private_dir)
    with pytest.raises(launcher.LauncherError):
        launcher.validate(config, private_dir, check=True)


def test_validate_rejects_invalid_coding_timeout(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    repo = _fixture_repo(private_dir.parent, f"trusted-literal-{private_dir.name}")
    config = config_file(private_dir, coding={"repo": str(repo), "job_timeout_s": 0})
    token_file(private_dir)
    with pytest.raises(launcher.LauncherError):
        launcher.validate(config, private_dir, check=True)


def test_validate_rejects_coding_repo_inside_data_dir(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir, coding={"repo": str(private_dir / "repo")})
    token_file(private_dir)
    with pytest.raises(launcher.LauncherError):
        launcher.validate(config, private_dir, check=True)


def test_validate_rejects_relative_coding_repo(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir, coding={"repo": "relative/repo"})
    token_file(private_dir)
    with pytest.raises(launcher.LauncherError):
        launcher.validate(config, private_dir, check=True)


async def test_serve_wires_native_coding_executor(private_dir: Path, monkeypatch) -> None:
    import uvicorn

    from agency.admission.models import OwnerPrincipal
    from agency.prototype import pilot_launcher as launcher

    repo = _fixture_repo(private_dir.parent, f"trusted-literal-{private_dir.name}")
    config = config_file(private_dir, coding={"repo": str(repo)})
    settings = launcher.validate(config, private_dir)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            app = self.app
            pilot = app.state.pilot
            seen["coding"] = getattr(pilot, "_coding", None)
            seen["workspace"] = pilot._workspace_id
            async with app.router.lifespan_context(app):
                principal = OwnerPrincipal("synthetic-owner", "local", "synthetic-browser")
                assert (await pilot.capabilities(principal)).ready
                coding = pilot._coding
                assert coding is not None
                assert coding.profile.profile_id == "literal-assignment-v1"
                assert coding.profile.workspace_id == pilot._workspace_id
                assert coding.profile.repo == repo

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["coding"] is not None
    assert seen["workspace"]


def test_validate_synthesizes_default_coding_config_when_absent(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir)
    token_file(private_dir)
    settings = launcher.validate(config, private_dir, check=True)
    assert settings.config.coding is not None
    assert settings.coding_synthesized is True
    assert settings.config.coding.repo == str(private_dir / "coding-fixture")
    assert settings.config.coding.job_timeout_s == 60.0
    # The read-only check path must not provision the fixture repo.
    assert not (private_dir / "coding-fixture").exists()


def test_validate_tolerates_broken_synthesized_fixture_repo(private_dir: Path) -> None:
    """H1: a pre-existing broken synthesized fixture must not block startup;
    serve() degrades it (explicit sections keep failing validate)."""
    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir)
    token_file(private_dir)
    (private_dir / "coding-fixture").mkdir()
    settings = launcher.validate(config, private_dir, check=True)
    assert settings.coding_synthesized is True


def test_default_coding_config_helper_uses_model_timeout(private_dir: Path) -> None:
    from agency.prototype import pilot_launcher as launcher

    default = launcher._default_coding_config(private_dir)
    assert default.repo == str(private_dir / "coding-fixture")
    assert default.job_timeout_s == launcher._CodingConfig.model_fields["job_timeout_s"].default


async def test_serve_defaults_coding_executor_when_absent(private_dir: Path, monkeypatch) -> None:
    import uvicorn

    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir)
    settings = launcher.validate(config, private_dir)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            seen["coding"] = getattr(self.app.state.pilot, "_coding", None)

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["coding"] is not None
    repo = private_dir / "coding-fixture"
    assert (repo / "m.py").read_bytes() == b"x = 1\n"
    assert (repo / ".git").is_dir()


async def test_serve_wires_inventory_registries(private_dir: Path, monkeypatch) -> None:
    """LT-39: the pilot build wires prompt/workflow registries and the factory."""
    import uvicorn

    from agency.prototype import pilot_launcher as launcher
    from agency.prototype.inventories_api import inventory_state

    config = config_file(private_dir)
    settings = launcher.validate(config, private_dir)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            app = self.app
            seen["factory"] = getattr(app.state, "factory", None)
            seen["prompt_registry"] = getattr(app.state, "prompt_registry", None)
            seen["workflow_registry"] = getattr(app.state, "workflow_registry", None)
            for kind in ("blueprints", "prompts", "workflows"):
                seen[kind] = inventory_state(app, kind)

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["factory"] is not None
    assert seen["prompt_registry"] is not None
    assert seen["workflow_registry"] is not None
    for kind in ("blueprints", "prompts", "workflows"):
        entry = seen[kind]
        assert entry["available"] is True, entry
        assert entry["fix"] is None
        assert "_" not in entry["message"]
    # Launcher-owned registries are closed on shutdown.
    assert seen["factory"]._conn is None  # type: ignore[attr-defined]
    assert seen["prompt_registry"]._conn is None  # type: ignore[attr-defined]


async def test_serve_synthesized_coding_degrades_when_repo_setup_fails(
    private_dir: Path, monkeypatch
) -> None:
    """H1: git-less host must not block pilot startup for the default fixture."""
    import uvicorn

    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir)
    settings = launcher.validate(config, private_dir)
    assert settings.coding_synthesized is True

    def _no_git(repo: Path) -> None:
        raise launcher.LauncherError("invalid_configuration")

    monkeypatch.setattr(launcher, "_ensure_coding_repo", _no_git)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            seen["coding"] = getattr(self.app.state.pilot, "_coding", None)

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["coding"] is None


async def test_serve_explicit_coding_still_fails_closed_when_repo_setup_fails(
    private_dir: Path, monkeypatch
) -> None:
    """H1: an explicit coding section stays fail-closed (never silently dropped)."""
    import uvicorn

    from agency.prototype import pilot_launcher as launcher

    repo = private_dir.parent / f"explicit-literal-{private_dir.name}"
    config = config_file(private_dir, coding={"repo": str(repo)})
    settings = launcher.validate(config, private_dir)
    assert settings.coding_synthesized is False

    def _no_git(path: Path) -> None:
        raise launcher.LauncherError("invalid_configuration")

    monkeypatch.setattr(launcher, "_ensure_coding_repo", _no_git)

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            raise AssertionError("serve must not reach the server")

    monkeypatch.setattr(uvicorn, "Server", Server)
    with pytest.raises(launcher.LauncherError):
        await launcher.serve(settings)


async def test_serve_inventory_wiring_degrades_when_prompt_registry_fails(
    private_dir: Path, monkeypatch
) -> None:
    """H4: a broken registry constructor must not crash pilot startup."""
    import uvicorn

    from agency.factory.prompts import PromptRegistry
    from agency.prototype import pilot_launcher as launcher
    from agency.prototype.inventories_api import inventory_state

    def _broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic prompt registry failure")

    monkeypatch.setattr(PromptRegistry, "__init__", _broken)
    config = config_file(private_dir)
    settings = launcher.validate(config, private_dir)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            app = self.app
            for kind in ("blueprints", "prompts", "workflows"):
                seen[kind] = inventory_state(app, kind)

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["prompts"]["available"] is False  # type: ignore[index]
    assert seen["prompts"]["reason"] == "prompts_registry_unavailable"  # type: ignore[index]
    assert seen["blueprints"]["available"] is True  # type: ignore[index]
    assert seen["workflows"]["available"] is True  # type: ignore[index]


async def test_wire_inventory_registries_import_failure_is_not_fatal(
    tmp_path: Path, monkeypatch
) -> None:
    """H4/M1: a broken import degrades one inventory; wired stores get closed."""
    import sys
    from contextlib import AsyncExitStack
    from types import SimpleNamespace

    from agency.prototype import pilot_launcher as launcher

    closed: list[str] = []

    class _Fake:
        def __init__(self, name: str) -> None:
            self._name = name

        def close(self) -> None:
            closed.append(self._name)

    factory, prompts = _Fake("factory"), _Fake("prompts")
    butler = SimpleNamespace(_factory=factory, _prompt_registry=prompts)
    orchestrator = SimpleNamespace(_factory=None, _config={}, _workflow_registry=None)
    app = SimpleNamespace(state=SimpleNamespace())
    monkeypatch.setitem(sys.modules, "agency.workflows.registry", None)
    stack = AsyncExitStack()
    launcher._wire_inventory_registries(app, butler, orchestrator, tmp_path, stack)
    assert app.state.factory is factory
    assert app.state.prompt_registry is prompts
    assert getattr(app.state, "workflow_registry", None) is None
    await stack.aclose()
    # M1: reused stores are closed by the launcher stack too.
    assert sorted(closed) == ["factory", "prompts"]


async def test_restart_validate_after_serve_with_fixture_dirs(
    private_dir: Path, monkeypatch
) -> None:
    """H2/M3: restart validate passes with serve-created stores; the evidence
    dir (unlike fixture/worktrees) must pass ACL verification."""
    import shutil

    import uvicorn

    from agency.prototype import pilot_launcher as launcher

    config = config_file(private_dir)
    token_file(private_dir)
    settings = launcher.validate(config, private_dir)

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            pass

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert (private_dir / "factory.db").is_file()
    assert (private_dir / "prompts.db").is_file()
    assert (private_dir / "workflows.db").is_file()
    assert (private_dir / "coding-fixture" / "m.py").is_file()

    worktrees = private_dir / "coding-fixture-worktrees"
    worktrees.mkdir(exist_ok=True)
    evidence = private_dir / "coding-fixture-evidence"
    evidence.mkdir(exist_ok=True)
    protect(evidence)
    # Restart-shaped validation passes with the full post-serve tree present.
    launcher.validate(config, private_dir, check=True)
    # H2: an unprotected evidence dir is NOT skipped and must fail closed.
    shutil.rmtree(evidence)
    evidence.mkdir()
    with pytest.raises(launcher.LauncherError):
        launcher.validate(config, private_dir, check=True)


async def test_serve_provisions_missing_coding_repo(private_dir: Path, monkeypatch) -> None:
    import uvicorn

    from agency.prototype import pilot_launcher as launcher

    repo = private_dir.parent / f"provisioned-literal-{private_dir.name}"
    config = config_file(private_dir, coding={"repo": str(repo)})
    settings = launcher.validate(config, private_dir)
    seen: dict[str, object] = {}

    class Server:
        def __init__(self, config: uvicorn.Config) -> None:
            self.app = config.app

        async def serve(self) -> None:
            seen["coding"] = getattr(self.app.state.pilot, "_coding", None)

    monkeypatch.setattr(uvicorn, "Server", Server)
    await launcher.serve(settings)
    assert seen["coding"] is not None
    assert (repo / "m.py").read_bytes() == b"x = 1\n"
    assert (repo / ".git").is_dir()
