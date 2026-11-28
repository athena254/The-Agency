"""ACP server core — JSON-RPC 2.0 over stdio.

Wire format: one JSON-RPC 2.0 object per line on stdin, one object per line on
stdout. Supported methods are ``initialize``, ``session/new``,
``session/prompt`` and ``session/cancel``. A prompt emits zero or more
``session/update`` notifications before its result. Unknown methods fail closed
with JSON-RPC ``-32601``.

Bound recording (``docs/SPEC_KNOWN_PEER_PROTOCOL.md`` and
``docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md``): this server invents no
actuation authority. A prompt is admitted into the existing kernel task
lifecycle through ``TaskManager``; it never marks a task terminal, never
executes a task itself, and never fabricates a peer grant, quorum rule or
execution authorization. Peer execution stays disabled, so the default prompt
outcome carries ``queued_not_executed`` and ``peer_execution_disabled``
caveats. Everything the specs mark UNDECIDED (fault bounds, membership,
thresholds, finality) is left unimplemented rather than guessed. ACP is
stdio-only: no socket is bound and no network surface is opened.

The pieces stay composable: the transport owns bytes, this dispatcher owns
sessions and JSON-RPC, the injected prompt handler owns work, and the kernel
owns the task lifecycle. An optional :class:`~agency.acp.runtime.AcpRuntime`
binds each session to one registered agent and to the shared kernel queue, so
ACP admits work into the existing runtime instead of a parallel one; the
binding resolves identity only and never authorizes execution.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TextIO
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency import __version__
from agency.acp.runtime import AcpRuntime, AcpRuntimeError

if TYPE_CHECKING:
    from agency.kernel.tasks import TaskManager

PROTOCOL_VERSION = 1
SERVER_NAME = "agency"
TASK_TITLE_CHARS = 80
MAX_CHUNK_CHARS = 24_000

Notify = Callable[[dict[str, Any]], None]


class AcpError(Exception):
    """A JSON-RPC error carrying a stable public code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AcpConfig(BaseModel):
    """Fail-closed bounds for the ACP surface."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_prompt_chars: int = Field(default=24_000, ge=1, le=200_000)
    max_sessions: int = Field(default=64, ge=1, le=4096)


class InitializeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    protocolVersion: int | None = None
    clientInfo: dict[str, Any] | None = None


class NewSessionParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    cwd: str = Field(default="", max_length=4096)
    mcpServers: list[dict[str, Any]] = Field(default_factory=list)
    agentId: str | None = Field(default=None, min_length=1, max_length=128)


class PromptMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    type: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=MAX_CHUNK_CHARS)


class PromptParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    sessionId: str = Field(min_length=1, max_length=128)
    prompt: list[PromptMessage] = Field(min_length=1, max_length=64)


class CancelParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    sessionId: str = Field(min_length=1, max_length=128)


class PromptOutcome(BaseModel):
    """What a prompt handler returns to the dispatcher."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = ""
    caveats: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


PromptHandler = Callable[[str, str, asyncio.Event], Awaitable[PromptOutcome]]


class TextContent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["text"] = "text"
    text: str


class AgentMessageChunk(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sessionUpdate: Literal["agent_message_chunk"] = "agent_message_chunk"
    content: TextContent


class SessionUpdateParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sessionId: str = Field(min_length=1, max_length=128)
    update: AgentMessageChunk


class SessionUpdateNotification(BaseModel):
    """A wire-valid ACP ``session/update`` notification.

    ``extra="forbid"`` on every layer makes the shape a guarantee at the
    emission point rather than a convention a client has to re-check.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    jsonrpc: Literal["2.0"] = "2.0"
    method: Literal["session/update"] = "session/update"
    params: SessionUpdateParams


@dataclass(slots=True)
class _Session:
    session_id: str
    cwd: str
    agent_id: str | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


def _parse(model: type[BaseModel], params: dict[str, Any]) -> Any:
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        errors = exc.errors()
        loc = ".".join(str(part) for part in errors[0]["loc"]) if errors else "unknown"
        raise AcpError(-32602, f"invalid params: {loc}") from exc


class AcpServer:
    """Transport-agnostic ACP dispatcher.

    ``handle`` accepts one decoded JSON-RPC message and returns a response dict,
    or ``None`` for a notification (a message without an ``id``). Notifications
    produced during a prompt are delivered through the optional ``notify``
    callback in emission order, ahead of the prompt's own response.
    """

    def __init__(
        self,
        config: AcpConfig | None = None,
        *,
        tasks: TaskManager | None = None,
        runtime: AcpRuntime | None = None,
        prompt_handler: PromptHandler | None = None,
    ) -> None:
        self.config = config or AcpConfig()
        from agency.kernel.tasks import TaskManager

        self._runtime = runtime
        self._tasks: TaskManager = (
            runtime.tasks
            if runtime is not None
            else (tasks if tasks is not None else TaskManager())
        )
        self._prompt_handler = prompt_handler or self._kernel_prompt
        self._sessions: dict[str, _Session] = {}
        self._lock = asyncio.Lock()

    @property
    def tasks(self) -> TaskManager:
        """The kernel queue prompts are admitted into."""
        return self._tasks

    def capabilities(self) -> dict[str, Any]:
        return {
            "prompt": {"text": True},
            "session": {"new": True, "prompt": True, "cancel": True},
            "updates": {"session/update": True},
        }

    def server_info(self) -> dict[str, Any]:
        return {"name": SERVER_NAME, "version": __version__}

    async def handle(self, payload: Any, *, notify: Notify | None = None) -> dict[str, Any] | None:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise AcpError(-32600, "invalid request")
        method = payload.get("method")
        if not isinstance(method, str) or not method:
            raise AcpError(-32600, "invalid request")
        rpc_id = payload.get("id")
        params = payload.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise AcpError(-32600, "invalid params")

        if method == "initialize":
            _parse(InitializeParams, params)
            result: dict[str, Any] = {
                "protocolVersion": PROTOCOL_VERSION,
                "serverInfo": self.server_info(),
                "capabilities": self.capabilities(),
            }
        elif method == "session/new":
            result = await self._new_session(params)
        elif method == "session/prompt":
            result = await self._prompt(params, notify)
        elif method == "session/cancel":
            result = await self._cancel(params)
        else:
            raise AcpError(-32601, f"method not found: {method}")

        if rpc_id is None:
            return None
        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}

    async def _new_session(self, params: dict[str, Any]) -> dict[str, Any]:
        parsed = _parse(NewSessionParams, params)
        agent_id: str | None = None
        if self._runtime is not None:
            try:
                agent_id = self._runtime.bind_agent(parsed.agentId)
            except AcpRuntimeError as exc:
                raise AcpError(-32602, str(exc)) from exc
        async with self._lock:
            if len(self._sessions) >= self.config.max_sessions:
                raise AcpError(-32000, "session limit reached")
            session_id = str(uuid4())
            self._sessions[session_id] = _Session(
                session_id=session_id, cwd=parsed.cwd, agent_id=agent_id
            )
        result: dict[str, Any] = {"sessionId": session_id}
        if agent_id is not None:
            result["agentId"] = agent_id
        return result

    def _session(self, session_id: str) -> _Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise AcpError(-32602, "unknown sessionId")
        return session

    async def _prompt(self, params: dict[str, Any], notify: Notify | None) -> dict[str, Any]:
        parsed = _parse(PromptParams, params)
        session = self._session(parsed.sessionId)
        text = "\n".join(message.text for message in parsed.prompt)
        if len(text) > self.config.max_prompt_chars:
            raise AcpError(-32602, "prompt exceeds max_prompt_chars")

        if session.cancel_event.is_set():
            self._emit_update(notify, session.session_id, "[cancelled]")
            return {"stopReason": "cancelled"}

        outcome = await self._prompt_handler(session.session_id, text, session.cancel_event)
        if outcome.text:
            self._emit_update(notify, session.session_id, outcome.text[:MAX_CHUNK_CHARS])
        result: dict[str, Any] = {
            "stopReason": "cancelled" if session.cancel_event.is_set() else "end_turn"
        }
        if outcome.caveats or outcome.meta:
            result["meta"] = {"caveats": list(outcome.caveats), **outcome.meta}
        return result

    async def _cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        parsed = _parse(CancelParams, params)
        self._session(parsed.sessionId).cancel_event.set()
        return {}

    async def _kernel_prompt(
        self, session_id: str, text: str, cancel_event: asyncio.Event
    ) -> PromptOutcome:
        if cancel_event.is_set():
            return PromptOutcome(caveats=["cancelled"])
        agent_id = self._session(session_id).agent_id
        if self._runtime is not None and agent_id is not None:
            try:
                agent_id = self._runtime.bind_agent(agent_id)
            except AcpRuntimeError as exc:
                raise AcpError(-32602, str(exc)) from exc
        task_input: dict[str, Any] = {"sessionId": session_id, "prompt": text}
        if agent_id is not None:
            task_input["agentId"] = agent_id
        task = await self._tasks.create_task(
            title=text[:TASK_TITLE_CHARS],
            created_by=agent_id or "acp",
            input=task_input,
        )
        return PromptOutcome(
            text=f"Task {task.task_id} accepted into the Agency kernel.",
            caveats=["queued_not_executed", "peer_execution_disabled"],
            meta={"taskId": task.task_id, "taskStatus": task.status.value},
        )

    @staticmethod
    def _emit_update(notify: Notify | None, session_id: str, text: str) -> None:
        if notify is None:
            return
        frame = SessionUpdateNotification(
            params=SessionUpdateParams(
                sessionId=session_id,
                update=AgentMessageChunk(content=TextContent(text=text)),
            )
        )
        notify(frame.model_dump())


def _error_envelope(code: int, message: str, rpc_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def _emit(stream: TextIO, message: dict[str, Any]) -> None:
    stream.write(json.dumps(message, ensure_ascii=False, default=str) + "\n")
    stream.flush()


async def _serve_lines(stdin: TextIO, stdout: TextIO, server: AcpServer) -> int:
    for line in stdin:
        stripped = line.strip()
        if not stripped:
            continue
        rpc_id: Any = None
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            _emit(stdout, _error_envelope(-32700, "parse error", None))
            continue
        if isinstance(payload, dict):
            rpc_id = payload.get("id")
        try:
            response = await server.handle(payload, notify=lambda message: _emit(stdout, message))
        except AcpError as exc:
            response = _error_envelope(exc.code, exc.message, rpc_id)
        except Exception as exc:  # noqa: BLE001 - a crash must become a JSON-RPC error
            response = _error_envelope(-32603, f"internal error: {type(exc).__name__}", rpc_id)
        if response is not None:
            _emit(stdout, response)
    return 0


def process_stream(stdin: TextIO, stdout: TextIO, *, server: AcpServer | None = None) -> int:
    """Serve newline-delimited JSON-RPC on one event loop for the whole stream."""
    return asyncio.run(_serve_lines(stdin, stdout, server or AcpServer()))


def serve_stdio(config: AcpConfig | None = None) -> int:
    """Serve ACP over stdio, routing logs to stderr to keep stdout parseable."""
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(colors=False),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    return process_stream(sys.stdin, sys.stdout, server=AcpServer(config))


__all__ = [
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "AcpConfig",
    "AcpError",
    "AcpServer",
    "AgentMessageChunk",
    "PromptOutcome",
    "SessionUpdateNotification",
    "SessionUpdateParams",
    "TextContent",
    "process_stream",
    "serve_stdio",
]
