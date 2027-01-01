"""Concrete IDE session workers bound to ``GenerationOutput`` and worktrees."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agency.forge.worker_command import (
    CODEX_WORKER,
    build_worker_command,
    codex_executable,
    worker_command,
)
from agency.ide.adapters import GenerationOutput
from agency.ide.service import IdeService, ProfileSpec, WorkerFactory

CommandResolver = Callable[..., list[str]]


def resolve_worker_command(
    profile: ProfileSpec, prompt: str, *, provider_session_id: str = ""
) -> list[str]:
    """Resolve the argv for one IDE turn according to the approved profile."""
    if profile.executor == "pty":
        if os.name == "nt":
            return ["powershell", "-NoProfile", "-NonInteractive", "-Command", prompt]
        return ["sh", "-c", prompt]

    model = os.getenv("AGENCY_IDE_MODEL", "").strip()
    if model != CODEX_WORKER and shutil.which("opencode"):
        cmd = list(build_worker_command(model=model))
        if profile.supports_resume and provider_session_id.strip():
            cmd.extend(("--session", provider_session_id.strip()))
        cmd.append(prompt)
        return cmd

    if codex_executable():
        return [
            part.replace("{task}", prompt) if "{task}" in part else part
            for part in worker_command(CODEX_WORKER)
        ]

    raise RuntimeError("No IDE coding worker CLI available (opencode or codex)")


class IdeWorker:
    """Runs one IDE turn in the session's isolated worktree and streams output."""

    def __init__(
        self,
        service: IdeService,
        profile: ProfileSpec,
        *,
        command_resolver: CommandResolver = resolve_worker_command,
    ) -> None:
        self._service = service
        self._profile = profile
        self._command_resolver = command_resolver
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._active_turns: dict[str, str] = {}

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None:
        session_id = str(session["id"])
        generation = int(session["generation"])
        sink = GenerationOutput(
            self._service.publish_output,
            session_id=session_id,
            generation=generation,
        )
        if turn is None:
            sink.emit("status", {"phase": "running"})
            return

        turn_id = str(turn["id"])
        prompt = str(turn.get("prompt") or "")
        provider_session_id = str(session.get("provider_session_id") or "")
        worktree = Path(str(session["worktree_ref"]))
        try:
            try:
                argv = self._command_resolver(
                    self._profile, prompt, provider_session_id=provider_session_id
                )
            except TypeError:
                argv = self._command_resolver(self._profile, prompt)
        except Exception as exc:  # noqa: BLE001 - fail closed and settle the turn
            sink.emit("error", {"message": str(exc)})
            self._service.settle_turn(
                turn_id,
                generation=generation,
                outcome="failed",
                terminal_reason="worker_unavailable",
            )
            return

        thread = threading.Thread(
            target=self._run_turn,
            args=(session_id, turn_id, generation, worktree, argv, sink),
            daemon=True,
        )
        thread.start()

    def _run_turn(
        self,
        session_id: str,
        turn_id: str,
        generation: int,
        worktree: Path,
        argv: list[str],
        sink: GenerationOutput,
    ) -> None:
        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(worktree),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            with self._lock:
                self._procs[session_id] = proc
                self._active_turns[session_id] = turn_id

            if proc.stdout is not None:
                recorded_session = False
                for line in proc.stdout:
                    if (
                        not recorded_session
                        and self._profile.supports_resume
                        and line.startswith("{")
                    ):
                        try:
                            event = json.loads(line)
                        except ValueError:
                            event = None
                        if isinstance(event, dict):
                            sid = event.get("sessionID") or event.get("session_id")
                            if isinstance(sid, str) and sid.strip():
                                self._service.record_provider_session(session_id, sid)
                                recorded_session = True
                    if sink.text("output", line) == 0 and not sink.writable:
                        break
            rc = proc.wait()
            self._service.settle_turn(
                turn_id,
                generation=generation,
                outcome="completed" if rc == 0 else "failed",
                terminal_reason="" if rc == 0 else f"exit_{rc}",
            )
        except Exception as exc:  # noqa: BLE001
            sink.emit("error", {"message": str(exc)})
            self._service.settle_turn(
                turn_id,
                generation=generation,
                outcome="failed",
                terminal_reason="worker_failed",
            )
        finally:
            with self._lock:
                if self._procs.get(session_id) is proc:
                    self._procs.pop(session_id, None)
                if self._active_turns.get(session_id) == turn_id:
                    self._active_turns.pop(session_id, None)

    def stop(self, session: dict[str, Any]) -> None:
        session_id = str(session["id"])
        generation = int(session["generation"])
        with self._lock:
            proc = self._procs.pop(session_id, None)
            turn_id = self._active_turns.pop(session_id, None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        if turn_id is not None:
            self._service.settle_turn(
                turn_id,
                generation=generation,
                outcome="interrupted",
                terminal_reason="stopped",
            )


def default_worker_factory(
    service: IdeService, *, command_resolver: CommandResolver = resolve_worker_command
) -> WorkerFactory:
    """Build a ``WorkerFactory`` bound to *service*."""
    return lambda profile: IdeWorker(service, profile, command_resolver=command_resolver)


def attach_default_workers(
    service: IdeService, *, command_resolver: CommandResolver = resolve_worker_command
) -> IdeService:
    """Attach the default live worker factory to *service* and return it."""
    service.set_worker_factory(default_worker_factory(service, command_resolver=command_resolver))
    return service


__all__ = [
    "IdeWorker",
    "attach_default_workers",
    "default_worker_factory",
    "resolve_worker_command",
]
