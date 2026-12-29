"""Tests for live IDE session workers and approved repository discovery."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from agency.admission.models import PilotError
from agency.ide.service import (
    IdeService,
    RepositorySpec,
    SessionScope,
    WorktreeHandle,
    repositories_from_env,
)
from agency.ide.store import IdeStore
from agency.ide.workers import attach_default_workers

SCOPE = SessionScope("owner-1", "default")


def _wait_turn(service: IdeService, turn_id: str, timeout: float = 5.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = service.get_turn(SCOPE, turn_id)
        if turn["state"] == "settled":
            return turn
        time.sleep(0.05)
    raise AssertionError(f"turn {turn_id} did not settle within {timeout}s")


def test_ide_worker_streams_output_and_completes_turn(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    worktree = tmp_path / "wt"
    repo.mkdir()
    worktree.mkdir()
    store = IdeStore(":memory:")
    service = attach_default_workers(
        IdeService(
            store,
            repositories=[RepositorySpec(id="repo", root=repo)],
            worktree_creator=lambda _r, _b, _ref, _w: WorktreeHandle(path=worktree, base_commit="abc123"),
        ),
        command_resolver=lambda _profile, prompt: [
            sys.executable,
            "-c",
            f"import pathlib, sys; print({prompt!r}); print(pathlib.Path.cwd().name)",
        ],
    )
    try:
        created, _ = service.create_session(
            SCOPE, "req-1", repository_id="repo", profile_id="agency-coding"
        )
        session_id = created["session"]["id"]
        submitted, _ = service.submit_turn(SCOPE, session_id, "turn-1", "hello ide")
        settled = _wait_turn(service, submitted["turn"]["id"])
        assert settled["outcome"] == "completed"
        events = service.events(SCOPE, session_id)["events"]
        output = "".join(
            ev["payload"]["text"] for ev in events if ev["kind"] == "output"
        )
        assert "hello ide" in output
        assert "wt" in output
    finally:
        store.close()


def test_ide_worker_stop_terminates_and_settles_interrupted(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    worktree = tmp_path / "wt"
    repo.mkdir()
    worktree.mkdir()
    store = IdeStore(":memory:")
    service = attach_default_workers(
        IdeService(
            store,
            repositories=[RepositorySpec(id="repo", root=repo)],
            worktree_creator=lambda _r, _b, _ref, _w: WorktreeHandle(path=worktree, base_commit="abc123"),
        ),
        command_resolver=lambda _profile, _prompt: [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ],
    )
    try:
        created, _ = service.create_session(
            SCOPE, "req-1", repository_id="repo", profile_id="generic-cli"
        )
        session_id = created["session"]["id"]
        submitted, _ = service.submit_turn(SCOPE, session_id, "turn-1", "sleep")
        time.sleep(0.2)
        stopped, _ = service.stop_session(SCOPE, session_id, "stop-1")
        assert stopped["session"]["connection"] == "stopping"
        settled = _wait_turn(service, submitted["turn"]["id"])
        assert settled["outcome"] == "interrupted"
        assert settled["terminal_reason"] == "stopped"
    finally:
        store.close()


def test_repositories_from_env_clears_no_approved_repository(tmp_path: Path) -> None:
    repo = tmp_path / "The-Agency"
    repo.mkdir()
    store = IdeStore(":memory:")
    service = attach_default_workers(
        IdeService(store, repositories=repositories_from_env({"AGENCY_IDE_REPOS": str(repo)}))
    )
    try:
        opts = service.options()
        assert opts["reason"] is None
        assert opts["repositories"] == [{"id": "The-Agency", "available": True}]
    finally:
        store.close()


def test_ide_diff_and_close_session(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    worktree = tmp_path / "wt"
    repo.mkdir()
    worktree.mkdir()
    (worktree / "hello.txt").write_text("line 1\n", encoding="utf-8")
    store = IdeStore(":memory:")
    service = attach_default_workers(
        IdeService(
            store,
            repositories=[RepositorySpec(id="repo", root=repo)],
            worktree_creator=lambda _r, _b, _ref, _w: WorktreeHandle(path=worktree, base_commit="abc123"),
        )
    )
    try:
        created, _ = service.create_session(
            SCOPE, "req-1", repository_id="repo", profile_id="agency-coding"
        )
        session_id = created["session"]["id"]

        preview = service.diff(SCOPE, session_id, "hello.txt")
        assert preview["path"] == "hello.txt"
        assert "line 1" in preview["diff"]

        with pytest.raises(PilotError) as raised:
            service.diff(SCOPE, session_id, "../escape.txt")
        assert raised.value.code == "invalid_request"

        closed, replayed = service.close_session(SCOPE, session_id, "close-1")
        assert replayed is False
        assert closed["session"]["connection"] == "exited"

        again, replayed = service.close_session(SCOPE, session_id, "close-1")
        assert replayed is True
        assert again["session"]["connection"] == "exited"
    finally:
        store.close()
