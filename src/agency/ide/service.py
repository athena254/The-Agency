"""IDE session orchestration: scoped identity, idempotent starts, fencing.

The service owns what Agency owns in the IDE plan: session identity, the
owner/workspace scope, the approved repository binding, the reserved
worktree reference, request deduplication, the current generation, and the
bounded output history. Provider or terminal adapters (Tasks 2-4) own their
conversation and live process state behind the small :class:`Worker` seam.

Idempotency: every mutating operation is keyed by ``(scope, operation,
request_id)`` and stores its result with the payload digest. An exact replay
returns the original result; a changed payload under the same request id is
refused as a conflict. Worktree references are derived deterministically
from the same key and persisted as a launch intent *before* the worktree is
created, so a crash cannot leak an untracked worktree.

Generation fencing: a stop rotates the session generation. The previous
generation can no longer publish output or settle its turn; the supervisor
acts at the current generation instead.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from agency.admission.models import PilotError
from agency.forge.worktree import (
    WorktreeError,
    create_worktree,
    remove_worktree,
    snapshot_changes,
)
from agency.ide.store import (
    IdeStore,
    RequestReplay,
    SessionRecord,
    TurnRecord,
    new_id,
    now_iso,
)

REPOSITORIES_ENV = "AGENCY_IDE_REPOS"

DEFAULT_EVENT_PAGE = 200
MAX_EVENT_PAGE = 500
MAX_PROMPT_CHARS = 8000

_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
#: Terminal connection states: no further turns or stops are admitted.
_TERMINAL_CONNECTIONS = frozenset({"exited", "interrupted"})


@dataclass(frozen=True)
class SessionScope:
    """The authenticated owner and workspace every lookup is filtered by."""

    owner_id: str
    workspace_id: str = "default"

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id):
            if not isinstance(value, str) or _ID_PATTERN.fullmatch(value) is None:
                raise PilotError("invalid_request")

    @property
    def key(self) -> str:
        return f"{self.owner_id}|{self.workspace_id}"


@dataclass(frozen=True)
class RepositorySpec:
    """One server-side approved repository; the browser only ever sees ``id``."""

    id: str
    root: Path
    base_ref: str = "HEAD"


@dataclass(frozen=True)
class ProfileSpec:
    """An approved launch profile and the executor kind it maps to."""

    id: str
    executor: str
    adapter: str = ""
    adapter_version: str = ""
    supports_resume: bool = False


DEFAULT_PROFILES: tuple[ProfileSpec, ...] = (
    ProfileSpec("agency-coding", "native", adapter="agency-native"),
    ProfileSpec("opencode", "acp", adapter="opencode-acp", supports_resume=True),
    ProfileSpec("generic-cli", "pty", adapter="pywinpty"),
)


@dataclass(frozen=True)
class WorktreeHandle:
    path: Path
    base_commit: str


class Worker(Protocol):
    """The adapter seam: provider/terminal execution for one session."""

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None: ...

    def stop(self, session: dict[str, Any]) -> None: ...


WorktreeCreator = Callable[[Path, str, str, Path], WorktreeHandle]
WorkerFactory = Callable[[ProfileSpec], Worker]


def _digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def repositories_from_env(
    env: Mapping[str, str] | None = None,
) -> tuple[RepositorySpec, ...]:
    """Register approved repositories from ``AGENCY_IDE_REPOS``.

    Comma-separated absolute directory paths; the repository id is the
    directory name. Relative or missing paths are ignored (fail closed), so a
    typo can never widen the allowlist beyond a real, server-resolved root.
    """
    source = os.environ if env is None else env
    specs: dict[str, RepositorySpec] = {}
    for part in source.get(REPOSITORIES_ENV, "").split(","):
        candidate = part.strip()
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_absolute() or not path.is_dir():
            continue
        specs.setdefault(path.name, RepositorySpec(id=path.name, root=path))
    return tuple(specs.values())


def _resolve_commit(repo_root: Path, ref: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", ref],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise WorktreeError(f"cannot resolve {ref!r} in the approved repository")
    return proc.stdout.strip()


def _default_worktree_creator(
    repo_root: Path, branch: str, base_ref: str, worktree_root: Path
) -> WorktreeHandle:
    """Reuse the Forge worktree utility; the base commit is the resolved ref."""
    info = create_worktree(repo_root, branch, base_ref=base_ref, worktree_root=worktree_root)
    return WorktreeHandle(
        path=Path(info.worktree_path), base_commit=_resolve_commit(repo_root, base_ref)
    )


class IdeService:
    """Scoped, idempotent session service over one :class:`IdeStore`."""

    def __init__(
        self,
        store: IdeStore,
        *,
        repositories: Iterable[RepositorySpec] = (),
        profiles: Iterable[ProfileSpec] = DEFAULT_PROFILES,
        worktree_creator: WorktreeCreator | None = None,
        worker_factory: WorkerFactory | None = None,
        worktree_root: str | Path | None = None,
    ) -> None:
        self._store = store
        self._repositories = tuple(repositories)
        self._profiles = tuple(profiles)
        self._worktree_creator = worktree_creator or _default_worktree_creator
        self._worker_factory = worker_factory
        self._worktree_root = Path(worktree_root) if worktree_root is not None else None
        self._lock = threading.RLock()
        # Live workers are process state; after a restart this map is empty
        # and the persisted session is reconciled as interrupted (Task 1 keeps
        # the honest in-process view only).
        self._workers: dict[str, Worker] = {}

    # ------------------------------------------------------------------ #
    # Discovery
    # ------------------------------------------------------------------ #

    def options(self) -> dict[str, Any]:
        """Approved repository and profile IDs with availability reasons."""
        return {
            "repositories": [
                {"id": spec.id, "available": spec.root.is_dir()} for spec in self._repositories
            ],
            "profiles": [
                {
                    "id": spec.id,
                    "executor": spec.executor,
                    "adapter": spec.adapter,
                    "adapter_version": spec.adapter_version,
                    "supports_resume": spec.supports_resume,
                }
                for spec in self._profiles
            ],
            "actions": ["create_session", "turns", "stop", "close", "events", "changes", "diff"],
            "reason": None if self._repositories else "no_approved_repository",
        }

    # ------------------------------------------------------------------ #
    # Sessions
    # ------------------------------------------------------------------ #

    def create_session(
        self,
        scope: SessionScope,
        request_id: str,
        *,
        repository_id: str,
        profile_id: str,
        base_ref: str = "",
    ) -> tuple[dict[str, Any], bool]:
        _check_request_id(request_id)
        repository = self._repository(repository_id)
        profile = self._profile(profile_id)
        if profile.executor == "pty" and self._worker_factory is None:
            # Preflight names the missing dependency before anything exists.
            raise PilotError("disabled")
        digest = _digest(
            {"repository_id": repository_id, "profile_id": profile_id, "base_ref": base_ref}
        )
        scope_key = f"{scope.key}|create"
        with self._lock:
            replay = self._store.find_request(scope_key, "create", request_id)
            if replay is not None:
                return self._replay(replay, digest)
            session = self._new_session(scope, repository, profile, base_ref, request_id)
            # Launch intent first: the reserved worktree reference is durable
            # before the worktree exists.
            self._store.create_session(session)
            try:
                handle = self._worktree_creator(
                    repository.root,
                    f"ide/{session.id}",
                    session.base_ref,
                    Path(session.worktree_ref),
                )
            except (WorktreeError, OSError):
                self._store.update_session(session.id, connection="interrupted")
                self._store.remember_request(
                    scope_key,
                    "create",
                    request_id,
                    digest,
                    {"error": "worktree_failed", "session_id": session.id},
                )
                raise PilotError("store") from None
            session = self._store.update_session(
                session.id,
                worktree_ref=str(handle.path),
                base_commit=handle.base_commit,
                connection="running",
                interaction="idle",
            )
            body: dict[str, Any] = {"session": session.view()}
            if profile.executor == "pty":
                try:
                    self._start_worker(session, None)
                except Exception:  # noqa: BLE001 - a failed launch is recorded, never replayed
                    self._store.update_session(session.id, connection="interrupted")
                    self._store.remember_request(
                        scope_key,
                        "create",
                        request_id,
                        digest,
                        {"error": "worker_failed", "session_id": session.id},
                    )
                    raise PilotError("disabled") from None
            self._store.remember_request(scope_key, "create", request_id, digest, body)
            return body, False

    def list_sessions(self, scope: SessionScope) -> list[dict[str, Any]]:
        return [
            record.view()
            for record in self._store.list_sessions(scope.owner_id, scope.workspace_id)
        ]

    def get_session(self, scope: SessionScope, session_id: str) -> dict[str, Any]:
        return self._session(scope, session_id).view()

    def _new_session(
        self,
        scope: SessionScope,
        repository: RepositorySpec,
        profile: ProfileSpec,
        base_ref: str,
        request_id: str,
    ) -> SessionRecord:
        root = self._worktree_root or (
            repository.root.parent / f"{repository.root.name}-ide-worktrees"
        )
        reserved = root / _digest({"scope": scope.key})[:16] / _digest({"request": request_id})[:16]
        now = now_iso()
        return SessionRecord(
            id=new_id("ide"),
            owner_id=scope.owner_id,
            workspace_id=scope.workspace_id,
            repository_id=repository.id,
            repository_root=str(repository.root),
            base_ref=base_ref or repository.base_ref,
            base_commit="",
            worktree_ref=str(reserved),
            profile_id=profile.id,
            executor=profile.executor,
            connection="starting",
            interaction="unknown",
            evidence="pending",
            profile_revision=1,
            adapter=profile.adapter,
            adapter_version=profile.adapter_version,
            provider_session_id="",
            generation=1,
            created_at=now,
            updated_at=now,
        )

    # ------------------------------------------------------------------ #
    # Work (turns and stops)
    # ------------------------------------------------------------------ #

    def submit_turn(
        self, scope: SessionScope, session_id: str, request_id: str, prompt: str
    ) -> tuple[dict[str, Any], bool]:
        _check_request_id(request_id)
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
            raise PilotError("invalid_request")
        digest = _digest({"prompt": prompt})
        scope_key = f"{scope.key}|{session_id}|turn"
        with self._lock:
            session = self._session(scope, session_id)
            replay = self._store.find_request(scope_key, "turn", request_id)
            if replay is not None:
                return self._replay(replay, digest)
            if session.connection in _TERMINAL_CONNECTIONS:
                raise PilotError("conflict")
            if self._worker_factory is None:
                raise PilotError("disabled")
            turn = TurnRecord(
                id=new_id("trn"),
                session_id=session_id,
                request_id=request_id,
                payload_digest=digest,
                generation=session.generation,
                state="running",
                outcome="",
                terminal_reason="",
                evidence_ref="",
                created_at=now_iso(),
                settled_at="",
            )
            try:
                self._store.add_turn(turn)
            except sqlite3.IntegrityError:
                # One mutating turn per session/worktree at a time.
                raise PilotError("conflict") from None
            try:
                self._start_worker(session, turn, prompt=prompt)
            except Exception:
                self._store.settle_turn(
                    turn.id, turn.generation, outcome="failed", terminal_reason="worker_failed"
                )
                raise
            body: dict[str, Any] = {"turn": turn.view()}
            self._store.remember_request(scope_key, "turn", request_id, digest, body)
            return body, False

    def stop_session(
        self, scope: SessionScope, session_id: str, request_id: str
    ) -> tuple[dict[str, Any], bool]:
        _check_request_id(request_id)
        digest = _digest({})
        scope_key = f"{scope.key}|{session_id}|stop"
        with self._lock:
            session = self._session(scope, session_id)
            replay = self._store.find_request(scope_key, "stop", request_id)
            if replay is not None:
                return self._replay(replay, digest)
            if session.connection == "stopping" or session.connection in _TERMINAL_CONNECTIONS:
                body = {"session": session.view()}
                self._store.remember_request(scope_key, "stop", request_id, digest, body)
                return body, False
            # Rotate the generation first: late output or settlement from the
            # stopped generation is refused from here on.
            session = self._store.bump_generation(session_id, connection="stopping")
            worker = self._workers.get(session_id)
            if worker is not None:
                worker.stop(session.view())
            body = {"session": session.view()}
            self._store.remember_request(scope_key, "stop", request_id, digest, body)
            return body, False

    def close_session(
        self, scope: SessionScope, session_id: str, request_id: str
    ) -> tuple[dict[str, Any], bool]:
        """Stop any active worker, remove the isolated worktree and mark exited."""
        _check_request_id(request_id)
        digest = _digest({})
        scope_key = f"{scope.key}|{session_id}|close"
        with self._lock:
            session = self._session(scope, session_id)
            replay = self._store.find_request(scope_key, "close", request_id)
            if replay is not None:
                return self._replay(replay, digest)
            if session.connection != "exited":
                session = self._store.bump_generation(session_id, connection="stopping")
                worker = self._workers.pop(session_id, None)
                if worker is not None:
                    worker.stop(session.view())
                worktree = Path(session.worktree_ref)
                if worktree.is_dir():
                    try:
                        remove_worktree(session.repository_root, worktree)
                    except WorktreeError:
                        pass
                session = self._store.update_session(session_id, connection="exited")
            body = {"session": session.view()}
            self._store.remember_request(scope_key, "close", request_id, digest, body)
            return body, False

    # ------------------------------------------------------------------ #
    # Output and evidence
    # ------------------------------------------------------------------ #

    def publish_output(
        self, session_id: str, *, generation: int, kind: str, payload: dict[str, Any]
    ) -> int | None:
        """Append worker output; refused (``None``) for a stale generation."""
        return self._store.append_event(session_id, generation, kind, payload)

    def settle_turn(
        self,
        turn_id: str,
        *,
        generation: int,
        outcome: str,
        terminal_reason: str = "",
        evidence_ref: str = "",
    ) -> bool:
        """Settle a turn; refused (``False``) for a stale generation."""
        return self._store.settle_turn(turn_id, generation, outcome, terminal_reason, evidence_ref)

    def get_turn(self, scope: SessionScope, turn_id: str) -> dict[str, Any]:
        turn = self._store.get_turn(turn_id)
        if turn is None:
            raise PilotError("not_found")
        self._session(scope, turn.session_id)
        return turn.view()

    def events(
        self,
        scope: SessionScope,
        session_id: str,
        *,
        after: int = 0,
        limit: int = DEFAULT_EVENT_PAGE,
    ) -> dict[str, Any]:
        """Bounded reconnect window; includes the snapshot when truncated."""
        if not isinstance(after, int) or after < 0:
            raise PilotError("invalid_request")
        if not isinstance(limit, int) or not 1 <= limit <= MAX_EVENT_PAGE:
            raise PilotError("invalid_request")
        session = self._session(scope, session_id)
        page = self._store.events_after(session_id, after, limit)
        body: dict[str, Any] = {
            "events": [event.view() for event in page.events],
            "next_after": page.next_after,
            "truncated": page.truncated,
        }
        if page.truncated:
            body["session"] = session.view()
        return body

    def changes(self, scope: SessionScope, session_id: str) -> dict[str, Any]:
        """Read-only changed-file inspection of the session worktree."""
        session = self._session(scope, session_id)
        worktree = Path(session.worktree_ref)
        if not worktree.is_dir():
            raise PilotError("not_found")
        try:
            changed = snapshot_changes(worktree)
        except WorktreeError:
            raise PilotError("store") from None
        return {
            "session_id": session_id,
            "generation": session.generation,
            "files": sorted(changed),
        }

    def diff(self, scope: SessionScope, session_id: str, path: str = "") -> dict[str, Any]:
        """Bounded, path-confined diff (or untracked text preview) in the worktree."""
        session = self._session(scope, session_id)
        worktree = Path(session.worktree_ref)
        if not worktree.is_dir():
            raise PilotError("not_found")
        rel = path.strip()
        if rel:
            if "\x00" in rel:
                raise PilotError("invalid_request")
            candidate = Path(rel)
            if candidate.is_absolute() or ".." in candidate.parts:
                raise PilotError("invalid_request")
            resolved_root = worktree.resolve()
            resolved_target = (resolved_root / candidate).resolve()
            if not resolved_target.is_relative_to(resolved_root):
                raise PilotError("invalid_request")
        cmd = ["git", "-C", str(worktree), "diff", "HEAD"]
        if rel:
            cmd.extend(["--", rel])
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
        text = proc.stdout or ""
        if not text and rel:
            target = worktree / rel
            if target.is_file():
                raw = target.read_bytes()[:32769]
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = "[binary file]"
        max_chars = 32768
        truncated = len(text) > max_chars
        return {
            "session_id": session_id,
            "generation": session.generation,
            "path": rel,
            "diff": text[:max_chars],
            "truncated": truncated,
        }

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _repository(self, repository_id: str) -> RepositorySpec:
        for spec in self._repositories:
            if spec.id == repository_id:
                if not spec.root.is_dir():
                    raise PilotError("disabled")
                return spec
        raise PilotError("not_found")

    def _profile(self, profile_id: str) -> ProfileSpec:
        for spec in self._profiles:
            if spec.id == profile_id:
                return spec
        raise PilotError("not_found")

    def _session(self, scope: SessionScope, session_id: str) -> SessionRecord:
        record = self._store.get_session(session_id)
        if (
            record is None
            or record.owner_id != scope.owner_id
            or record.workspace_id != scope.workspace_id
        ):
            # Cross-scope reads are indistinguishable from missing ones.
            raise PilotError("not_found")
        return record

    def set_worker_factory(self, worker_factory: WorkerFactory | None) -> None:
        """Bind or replace the worker factory after service construction."""
        with self._lock:
            self._worker_factory = worker_factory

    def record_provider_session(self, session_id: str, provider_session_id: str) -> None:
        """Persist the provider-side session ID for resumable profiles."""
        cleaned = provider_session_id.strip()
        if cleaned:
            self._store.update_session(session_id, provider_session_id=cleaned)

    def _start_worker(
        self, session: SessionRecord, turn: TurnRecord | None, *, prompt: str | None = None
    ) -> None:
        if self._worker_factory is None:
            raise PilotError("disabled")
        worker = self._worker_factory(self._profile(session.profile_id))
        self._workers[session.id] = worker
        turn_payload = turn.view() if turn is not None else None
        if turn_payload is not None and prompt is not None:
            turn_payload["prompt"] = prompt
        worker.start(session.view(), turn_payload)

    def _replay(self, replay: RequestReplay, digest: str) -> tuple[dict[str, Any], bool]:
        if replay.payload_digest != digest:
            raise PilotError("conflict")
        if "error" in replay.result:
            raise PilotError("store")
        return replay.result, True


def _check_request_id(request_id: str) -> None:
    if not isinstance(request_id, str) or _ID_PATTERN.fullmatch(request_id) is None:
        raise PilotError("invalid_request")


__all__ = [
    "DEFAULT_EVENT_PAGE",
    "DEFAULT_PROFILES",
    "MAX_EVENT_PAGE",
    "MAX_PROMPT_CHARS",
    "REPOSITORIES_ENV",
    "IdeService",
    "ProfileSpec",
    "RepositorySpec",
    "SessionScope",
    "Worker",
    "WorktreeHandle",
    "repositories_from_env",
]
