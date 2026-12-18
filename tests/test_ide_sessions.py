"""IDE session store and scoped API (Task 1 of the agentic development plan).

Covers the Task 1 acceptance criteria with a fake worker and a fake worktree
creator: same-key replay creates one worktree and session, a conflicting
replay refuses, two scopes are isolated, stale generations cannot settle, and
reconnect after pruning has a bounded result. One real-worktree test proves
the Forge worktree utility and the changes reader are wired for real.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.api.auth import Principal, TokenRegistry
from agency.ide.api import router
from agency.ide.service import (
    IdeService,
    RepositorySpec,
    SessionScope,
    WorktreeHandle,
)
from agency.ide.store import IdeStore

TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
SCOPE = SessionScope("owner-a", "ws-alpha")


# --------------------------------------------------------------------------- #
# Fakes: a fake worktree creator and a fake worker qualify persistence first.
# --------------------------------------------------------------------------- #


class FakeWorktrees:
    """Records calls and snapshots the persisted launch intent at call time."""

    def __init__(self, store: IdeStore, scope: SessionScope) -> None:
        self.store = store
        self.scope = scope
        self.calls: list[tuple[Path, str, str, Path]] = []
        self.intents: list[list[Any]] = []

    def __call__(
        self, repo_root: Path, branch: str, base_ref: str, worktree_root: Path
    ) -> WorktreeHandle:
        self.calls.append((Path(repo_root), branch, base_ref, Path(worktree_root)))
        self.intents.append(self.store.list_sessions(self.scope.owner_id, self.scope.workspace_id))
        path = Path(worktree_root) / branch.replace("/", "-")
        path.mkdir(parents=True, exist_ok=True)
        return WorktreeHandle(path=path, base_commit="b" * 40)


class FakeWorker:
    def __init__(self) -> None:
        self.started: list[tuple[str, str | None, int]] = []
        self.stopped: list[str] = []

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None:
        self.started.append(
            (session["id"], turn["id"] if turn is not None else None, session["generation"])
        )

    def stop(self, session: dict[str, Any]) -> None:
        self.stopped.append(session["id"])


def _unexpected_worktree(*_args: Any, **_kwargs: Any) -> WorktreeHandle:
    raise AssertionError("worktree creation must not run in this test")


def _plain_worktree(
    repo_root: Path, branch: str, base_ref: str, worktree_root: Path
) -> WorktreeHandle:
    path = Path(worktree_root) / branch.replace("/", "-")
    path.mkdir(parents=True, exist_ok=True)
    return WorktreeHandle(path=path, base_commit="c" * 40)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture
def store(tmp_path: Path) -> Iterator[IdeStore]:
    instance = IdeStore(tmp_path / "ide.db")
    yield instance
    instance.close()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    return path


@pytest.fixture
def worktrees(store: IdeStore) -> FakeWorktrees:
    return FakeWorktrees(store, SCOPE)


@pytest.fixture
def worker() -> FakeWorker:
    return FakeWorker()


@pytest.fixture
def service(
    store: IdeStore,
    repo: Path,
    worktrees: FakeWorktrees,
    worker: FakeWorker,
    tmp_path: Path,
) -> IdeService:
    return IdeService(
        store,
        repositories=(RepositorySpec("repo", repo),),
        worktree_creator=worktrees,
        worker_factory=lambda _profile: worker,
        worktree_root=tmp_path / "worktrees",
    )


# --------------------------------------------------------------------------- #
# Store/service acceptance
# --------------------------------------------------------------------------- #


def test_same_key_replay_creates_one_worktree_and_session(
    service: IdeService, worktrees: FakeWorktrees
) -> None:
    first, replayed = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
    )
    assert replayed is False
    second, replayed = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
    )
    assert replayed is True
    assert first["session"]["id"] == second["session"]["id"]
    assert len(worktrees.calls) == 1
    assert len(service.list_sessions(SCOPE)) == 1
    # The launch intent (with the reserved worktree reference) was persisted
    # before the worktree existed.
    intent = worktrees.intents[0][0]
    assert intent.connection == "starting"
    assert intent.worktree_ref.startswith(str(worktrees.calls[0][3]))


def test_conflicting_replay_refuses(service: IdeService, worktrees: FakeWorktrees) -> None:
    service.create_session(SCOPE, "req-1", repository_id="repo", profile_id="agency-coding")
    with pytest.raises(PilotError) as raised:
        service.create_session(SCOPE, "req-1", repository_id="repo", profile_id="generic-cli")
    assert raised.value.code == "conflict"
    assert len(worktrees.calls) == 1
    assert len(service.list_sessions(SCOPE)) == 1


def test_unapproved_repository_refuses(service: IdeService) -> None:
    with pytest.raises(PilotError) as raised:
        service.create_session(
            SCOPE, "req-x", repository_id="elsewhere", profile_id="agency-coding"
        )
    assert raised.value.code == "not_found"


def test_two_scopes_are_isolated(service: IdeService, worktrees: FakeWorktrees) -> None:
    alpha, _ = service.create_session(
        SessionScope("owner-a", "ws-alpha"),
        "req-1",
        repository_id="repo",
        profile_id="agency-coding",
    )
    beta, _ = service.create_session(
        SessionScope("owner-b", "ws-beta"),
        "req-1",
        repository_id="repo",
        profile_id="agency-coding",
    )
    assert alpha["session"]["id"] != beta["session"]["id"]
    assert len(worktrees.calls) == 2
    assert [row["id"] for row in service.list_sessions(SessionScope("owner-a", "ws-alpha"))] == [
        alpha["session"]["id"]
    ]
    assert [row["id"] for row in service.list_sessions(SessionScope("owner-b", "ws-beta"))] == [
        beta["session"]["id"]
    ]
    for foreign in (
        SessionScope("owner-b", "ws-beta"),
        SessionScope("owner-a", "ws-other"),
    ):
        with pytest.raises(PilotError) as raised:
            service.get_session(foreign, alpha["session"]["id"])
        assert raised.value.code == "not_found"


def test_turn_replay_and_single_writer(service: IdeService, worker: FakeWorker) -> None:
    created, _ = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
    )
    session_id = created["session"]["id"]
    first, replayed = service.submit_turn(SCOPE, session_id, "turn-1", "hello")
    assert replayed is False
    assert first["turn"]["state"] == "running"
    # The PTY profile started at creation; the turn start follows it.
    assert worker.started == [
        (session_id, None, first["turn"]["generation"]),
        (session_id, first["turn"]["id"], first["turn"]["generation"]),
    ]
    starts_before_replay = list(worker.started)
    again, replayed = service.submit_turn(SCOPE, session_id, "turn-1", "hello")
    assert replayed is True
    assert again["turn"]["id"] == first["turn"]["id"]
    assert worker.started == starts_before_replay
    # One mutating turn per session/worktree.
    with pytest.raises(PilotError) as raised:
        service.submit_turn(SCOPE, session_id, "turn-2", "again")
    assert raised.value.code == "conflict"
    # A changed payload under a used request id is a conflict, not a replay.
    with pytest.raises(PilotError) as raised:
        service.submit_turn(SCOPE, session_id, "turn-1", "changed payload")
    assert raised.value.code == "conflict"


def test_stale_generation_cannot_publish_or_settle(service: IdeService) -> None:
    created, _ = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
    )
    session_id = created["session"]["id"]
    turn, _ = service.submit_turn(SCOPE, session_id, "turn-1", "hello")
    turn_id = turn["turn"]["id"]
    generation = turn["turn"]["generation"]
    assert (
        service.publish_output(session_id, generation=generation, kind="output", payload={"n": 1})
        == 1
    )
    stopped, replayed = service.stop_session(SCOPE, session_id, "stop-1")
    assert replayed is False
    assert stopped["session"]["generation"] == generation + 1
    # The pre-stop generation can no longer publish output or settle its turn.
    assert (
        service.publish_output(session_id, generation=generation, kind="output", payload={"n": 2})
        is None
    )
    assert service.settle_turn(turn_id, generation=generation, outcome="completed") is False
    assert service.get_turn(SCOPE, turn_id)["state"] == "running"
    # The supervisor settles at the current generation instead.
    assert (
        service.settle_turn(
            turn_id, generation=generation + 1, outcome="interrupted", terminal_reason="stopped"
        )
        is True
    )
    assert (
        service.publish_output(
            session_id, generation=generation + 1, kind="status", payload={"state": "stopped"}
        )
        == 2
    )


def test_stop_replay_calls_worker_once(service: IdeService, worker: FakeWorker) -> None:
    created, _ = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
    )
    session_id = created["session"]["id"]
    first, replayed = service.stop_session(SCOPE, session_id, "stop-1")
    assert replayed is False
    second, replayed = service.stop_session(SCOPE, session_id, "stop-1")
    assert replayed is True
    assert first["session"]["generation"] == second["session"]["generation"]
    assert worker.stopped == [session_id]


def test_reconnect_after_pruning_is_bounded(tmp_path: Path, repo: Path) -> None:
    store = IdeStore(tmp_path / "bounded.db", max_events=5, retained_events=3)
    try:
        service = IdeService(
            store,
            repositories=(RepositorySpec("repo", repo),),
            worktree_creator=_plain_worktree,
            worktree_root=tmp_path / "worktrees",
        )
        created, _ = service.create_session(
            SCOPE, "req-1", repository_id="repo", profile_id="agency-coding"
        )
        session_id = created["session"]["id"]
        generation = created["session"]["generation"]
        for index in range(6):
            assert (
                service.publish_output(
                    session_id, generation=generation, kind="output", payload={"index": index}
                )
                == index + 1
            )
        # Reconnecting from 0 after pruning is bounded and says it truncated,
        # returning the current snapshot so the client can resynchronise.
        page = service.events(SCOPE, session_id, after=0)
        assert page["truncated"] is True
        assert [event["seq"] for event in page["events"]] == [4, 5, 6]
        assert page["next_after"] == 6
        assert page["session"]["id"] == session_id
        # A reconnect from a retained cursor is not truncated.
        tail = service.events(SCOPE, session_id, after=5)
        assert tail["truncated"] is False
        assert [event["seq"] for event in tail["events"]] == [6]
        assert "session" not in tail
        # The page is bounded by the requested limit.
        bounded = service.events(SCOPE, session_id, after=0, limit=2)
        assert [event["seq"] for event in bounded["events"]] == [4, 5]
        assert bounded["next_after"] == 5
    finally:
        store.close()


# --------------------------------------------------------------------------- #
# Real worktree + changes (Forge utility reuse)
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def _fixture_repo(root: Path) -> Path:
    repo = root / "real-repo"
    repo.mkdir()
    (repo / "m.py").write_bytes(b"x = 1\n")
    _git(repo, "init", "-q")
    for key, value in [
        ("user.name", "Synthetic Author"),
        ("user.email", "fixture@example.invalid"),
        ("core.autocrlf", "false"),
        ("core.hooksPath", str(root / "no-hooks")),
    ]:
        _git(repo, "config", key, value)
    _git(repo, "add", "m.py")
    _git(repo, "commit", "-qm", "synthetic trusted fixture")
    return repo


def test_real_worktree_session_reports_changes(store: IdeStore, tmp_path: Path) -> None:
    repo = _fixture_repo(tmp_path)
    service = IdeService(
        store,
        repositories=(RepositorySpec("repo", repo),),
        worktree_root=tmp_path / "wt",
    )
    created, _ = service.create_session(
        SCOPE, "req-real", repository_id="repo", profile_id="agency-coding"
    )
    session = created["session"]
    worktree = Path(session["worktree_ref"])
    assert (worktree / ".git").exists()
    assert session["base_commit"] == _git(repo, "rev-parse", "HEAD").strip()
    (worktree / "m.py").write_text("x = 2\n", encoding="utf-8")
    changes = service.changes(SCOPE, session["id"])
    assert changes["files"] == ["m.py"]


# --------------------------------------------------------------------------- #
# HTTP: owner token guard + scoped routes
# --------------------------------------------------------------------------- #


def _app(service: IdeService, *, caller: str = "owner-a") -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.ide_service = service
    app.state.token_registry = TokenRegistry(
        [(TOKEN, Principal(caller, "owner", frozenset({"tasks:read", "tasks:write"})))]
    )
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1")


async def test_http_owner_guard_and_scoped_session_flow(
    service: IdeService, worker: FakeWorker
) -> None:
    async with _client(_app(service)) as client:
        assert (await client.get("/api/pilot/ide/sessions")).status_code == 401
        client.headers["Authorization"] = f"Bearer {TOKEN}"

        options = await client.get("/api/pilot/ide/options")
        assert options.status_code == 200
        assert options.json()["repositories"] == [{"id": "repo", "available": True}]
        assert [profile["id"] for profile in options.json()["profiles"]] == [
            "agency-coding",
            "opencode",
            "generic-cli",
        ]

        created = await client.post(
            "/api/pilot/ide/sessions",
            json={"request_id": "req-http", "repository_id": "repo", "profile_id": "generic-cli"},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["session"]["id"]
        replayed = await client.post(
            "/api/pilot/ide/sessions",
            json={"request_id": "req-http", "repository_id": "repo", "profile_id": "generic-cli"},
        )
        assert replayed.status_code == 200, replayed.text
        assert replayed.json()["session"]["id"] == session_id

        listed = await client.get("/api/pilot/ide/sessions")
        assert listed.status_code == 200
        assert listed.json()["count"] == 1
        assert (await client.get("/api/pilot/ide/sessions?workspace_id=ws-beta")).json()[
            "count"
        ] == 0
        assert (
            await client.get(f"/api/pilot/ide/sessions/{session_id}?workspace_id=ws-beta")
        ).status_code == 404
        detail = await client.get(f"/api/pilot/ide/sessions/{session_id}")
        assert detail.status_code == 200
        assert detail.json()["generation"] == 1

        turn = await client.post(
            f"/api/pilot/ide/sessions/{session_id}/turns",
            json={"request_id": "turn-http", "prompt": "hello"},
        )
        assert turn.status_code == 202, turn.text
        events = await client.get(f"/api/pilot/ide/sessions/{session_id}/events")
        assert events.status_code == 200
        assert events.json()["events"] == []
        assert (
            await client.get(f"/api/pilot/ide/sessions/{session_id}/events?after=abc")
        ).status_code == 422

        stop = await client.post(
            f"/api/pilot/ide/sessions/{session_id}/stop", json={"request_id": "stop-http"}
        )
        assert stop.status_code == 202, stop.text
        assert worker.stopped == [session_id]

        invalid = await client.post("/api/pilot/ide/sessions", json={"request_id": "bad"})
        assert invalid.status_code == 422
        wrong_media = await client.post(
            "/api/pilot/ide/sessions",
            content=b"{}",
            headers={"content-type": "text/plain"},
        )
        assert wrong_media.status_code == 415


async def test_http_cross_owner_isolation(service: IdeService, store: IdeStore, repo: Path) -> None:
    other = IdeService(
        store,
        repositories=(RepositorySpec("repo", repo),),
        worktree_creator=_unexpected_worktree,
        worktree_root=repo.parent / "other-worktrees",
    )
    async with _client(_app(service)) as owner_a:
        owner_a.headers["Authorization"] = f"Bearer {TOKEN}"
        created = await owner_a.post(
            "/api/pilot/ide/sessions",
            json={"request_id": "req-http", "repository_id": "repo", "profile_id": "agency-coding"},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["session"]["id"]
    async with _client(_app(other, caller="owner-b")) as owner_b:
        owner_b.headers["Authorization"] = f"Bearer {TOKEN}"
        assert (await owner_b.get("/api/pilot/ide/sessions")).json()["count"] == 0
        assert (await owner_b.get(f"/api/pilot/ide/sessions/{session_id}")).status_code == 404


def test_v1_server_mounts_the_ide_router() -> None:
    from agency.api.server import ENABLED_AUTHED_PREFIXES, create_app

    application = create_app()
    # Included routers are not flattened into app.routes; the OpenAPI schema
    # is the stable projection of the mounted paths.
    paths = set(application.openapi()["paths"])
    assert "/api/pilot/ide/sessions" in paths
    assert "/api/pilot/ide/sessions/{session_id}/events" in paths
    assert "/api/pilot/ide" in ENABLED_AUTHED_PREFIXES
