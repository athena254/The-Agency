"""Adapter seams: provider conversations and terminal process state.

The service owns identity and generation fencing; an adapter owns only its
conversation or live process state. These tests drive fake adapters through
the real service and store, so the proof is about the seam itself: output is
bounded and attributed to the admitted generation, a superseded generation
writes nothing, and terminal state is honest about what is known.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from agency.ide.adapters import (
    MAX_OUTPUT_CHARS,
    GenerationOutput,
    ProcessState,
)
from agency.ide.service import IdeService, RepositorySpec, SessionScope, WorktreeHandle
from agency.ide.store import MAX_EVENT_BYTES, IdeStore

SCOPE = SessionScope("owner-a", "ws-alpha")
RAW_HANDLE_MARKER = "RAW_HANDLE_SENTINEL"


def _worktree(repo_root: Path, branch: str, base_ref: str, worktree_root: Path) -> WorktreeHandle:
    path = Path(worktree_root) / branch.replace("/", "-")
    path.mkdir(parents=True, exist_ok=True)
    return WorktreeHandle(path=path, base_commit="d" * 40)


class _FakeAdapter:
    """Binds one generation sink from the session it is started with."""

    def __init__(self) -> None:
        self.service: IdeService | None = None
        self._sink: GenerationOutput | None = None

    @property
    def sink(self) -> GenerationOutput:
        assert self._sink is not None
        return self._sink

    def _bind(self, session: dict[str, Any]) -> GenerationOutput:
        assert self.service is not None
        # Capture the generation at admission; the adapter never re-reads it.
        self._sink = GenerationOutput(
            self.service.publish_output,
            session_id=session["id"],
            generation=session["generation"],
        )
        return self._sink

    def stop(self, session: dict[str, Any]) -> None:
        # A straggling adapter keeps its stale sink on purpose: the fencing
        # test needs a write attempt from the superseded generation.
        pass


class FakeProvider(_FakeAdapter):
    """A provider conversation behind the service's Worker seam."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.cancelled = 0

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None:
        self._bind(session)

    def send(self, prompt: str) -> int:
        self.sent.append(prompt)
        return self.sink.text("message", prompt)

    def cancel(self) -> None:
        self.cancelled += 1


class _RawHandle:
    """Stands in for a process handle; it must never reach the owner."""

    marker = RAW_HANDLE_MARKER


class FakeTerminal(_FakeAdapter):
    """A terminal adapter that internally holds a handle it must never report."""

    def __init__(self) -> None:
        super().__init__()
        self._handle = _RawHandle()
        self._state = ProcessState("starting")

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None:
        self._bind(session)
        self._report()

    def state(self) -> ProcessState:
        return self._state

    def mark_running(self) -> None:
        self._state = ProcessState("running")
        self._report()

    def exit(self, code: int) -> None:
        self._state = ProcessState("exited", code)
        self._report()

    def _report(self) -> None:
        self.sink.emit("terminal", self._state.view())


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


def _service(store: IdeStore, repo: Path, tmp_path: Path, adapter: Any) -> IdeService:
    return IdeService(
        store,
        repositories=(RepositorySpec("repo", repo),),
        worktree_creator=_worktree,
        worker_factory=lambda _profile: adapter,
        worktree_root=tmp_path / "worktrees",
    )


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def service(store: IdeStore, repo: Path, tmp_path: Path, provider: FakeProvider) -> IdeService:
    instance = _service(store, repo, tmp_path, provider)
    provider.service = instance
    return instance


@pytest.fixture
def terminal() -> FakeTerminal:
    return FakeTerminal()


@pytest.fixture
def terminal_service(
    store: IdeStore, repo: Path, tmp_path: Path, terminal: FakeTerminal
) -> IdeService:
    instance = _service(store, repo, tmp_path, terminal)
    terminal.service = instance
    return instance


def _create(service: IdeService) -> str:
    created, _ = service.create_session(
        SCOPE, "req-1", repository_id="repo", profile_id="agency-coding"
    )
    return str(created["session"]["id"])


def _turn(service: IdeService, session_id: str) -> int:
    turn, _ = service.submit_turn(SCOPE, session_id, "turn-1", "hello")
    return int(turn["turn"]["generation"])


# --------------------------------------------------------------------------- #
# Provider conversation seam
# --------------------------------------------------------------------------- #


def test_fake_provider_streams_bounded_output_attributed_to_generation(
    service: IdeService, provider: FakeProvider
) -> None:
    session_id = _create(service)
    generation = _turn(service, session_id)

    text = "abcdefghij" * 250  # 2500 characters
    assert provider.send(text) == 3

    events = service.events(SCOPE, session_id)["events"]
    assert [event["kind"] for event in events] == ["message"] * 3
    assert [event["generation"] for event in events] == [generation] * 3
    assert [len(event["payload"]["text"]) for event in events] == [
        MAX_OUTPUT_CHARS,
        MAX_OUTPUT_CHARS,
        2500 - 2 * MAX_OUTPUT_CHARS,
    ]
    # Bounded, but lossless: the chunks reassemble the provider output.
    assert "".join(event["payload"]["text"] for event in events) == text


def test_empty_output_publishes_nothing(service: IdeService, provider: FakeProvider) -> None:
    session_id = _create(service)
    _turn(service, session_id)
    assert provider.send("") == 0
    assert service.events(SCOPE, session_id)["events"] == []


def test_output_chunks_stay_inside_the_store_payload_bound(
    service: IdeService, provider: FakeProvider
) -> None:
    session_id = _create(service)
    _turn(service, session_id)
    # Astral code points are the worst case: each is two \uXXXX escapes.
    assert provider.send("\U0001f600" * 3000) == 3
    events = service.events(SCOPE, session_id)["events"]
    assert len(events) == 3
    for event in events:
        encoded = json.dumps(event["payload"], sort_keys=True).encode("utf-8")
        assert len(encoded) <= MAX_EVENT_BYTES


def test_generation_output_validates_and_latches_after_refusal() -> None:
    published: list[int] = []

    def publish(
        session_id: str, *, generation: int, kind: str, payload: dict[str, Any]
    ) -> int | None:
        published.append(generation)
        return None  # the generation is always superseded

    for bad in (
        {"session_id": "", "generation": 1},
        {"session_id": "ide_1", "generation": 0},
        {"session_id": "ide_1", "generation": 1, "max_chars": 0},
    ):
        with pytest.raises(ValueError):
            GenerationOutput(publish, **bad)

    sink = GenerationOutput(publish, session_id="ide_1", generation=1)
    assert sink.writable is True
    assert sink.emit("message", {"text": "x"}) is None
    # Latched: the refusal is never retried (and a newer generation is never adopted).
    assert sink.writable is False
    assert sink.emit("message", {"text": "y"}) is None
    assert published == [1]
    with pytest.raises(TypeError):
        sink.text("message", 3)  # type: ignore[arg-type]


def test_superseded_generation_cannot_write(service: IdeService, provider: FakeProvider) -> None:
    session_id = _create(service)
    _turn(service, session_id)
    assert provider.send("before stop") == 1
    before = service.events(SCOPE, session_id)["events"]
    stopped, _ = service.stop_session(SCOPE, session_id, "stop-1")
    assert stopped["session"]["generation"] == 2

    # The straggler writes through its stale sink: refused, not retried.
    assert provider.send("late output") == 0
    after = service.events(SCOPE, session_id)["events"]
    assert after == before
    assert {event["generation"] for event in after} == {1}
    # The adapter kept the admitted generation; it never adopted the new one.
    assert provider.sink.generation == 1


# --------------------------------------------------------------------------- #
# Terminal process-state seam
# --------------------------------------------------------------------------- #


def test_process_state_reports_honest_phases() -> None:
    assert ProcessState("starting").view() == {"phase": "starting", "exit_code": None}
    assert ProcessState("running").view() == {"phase": "running", "exit_code": None}
    assert ProcessState("exited", 0).view() == {"phase": "exited", "exit_code": 0}
    assert ProcessState("exited", 130).view() == {"phase": "exited", "exit_code": 130}


@pytest.mark.parametrize(
    ("phase", "exit_code"),
    [("running", 0), ("starting", 1), ("exited", None), ("zombie", None)],
)
def test_process_state_rejects_dishonest_combinations(phase: str, exit_code: int | None) -> None:
    with pytest.raises(ValueError):
        ProcessState(phase, exit_code)


def test_terminal_state_is_reported_without_leaking_the_raw_handle(
    terminal_service: IdeService, terminal: FakeTerminal
) -> None:
    session_id = _create(terminal_service)
    _turn(terminal_service, session_id)
    terminal.mark_running()
    terminal.exit(3)

    events = [
        event
        for event in terminal_service.events(SCOPE, session_id)["events"]
        if event["kind"] == "terminal"
    ]
    assert [event["payload"] for event in events] == [
        {"phase": "starting", "exit_code": None},
        {"phase": "running", "exit_code": None},
        {"phase": "exited", "exit_code": 3},
    ]
    # Only the honest state crosses the seam: no handle, pid or pipe.
    assert [field.name for field in fields(ProcessState)] == ["phase", "exit_code"]
    assert all(set(event["payload"]) == {"phase", "exit_code"} for event in events)
    assert RAW_HANDLE_MARKER not in json.dumps([event["payload"] for event in events])
    assert terminal.state() == ProcessState("exited", 3)
