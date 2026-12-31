"""Forge MCP server — expose the Forge factory over MCP (stdio or HTTP).

The Agency already *consumes* MCP servers (``agency/tools/mcp_bridge.py``). This
module is the other direction: it exposes the Forge's own capabilities as MCP
tools so an external agent (Claude Code, Codex, opencode, a remote client) can
drive a governed build without shelling into this machine.

Design constraints (all deliberate, all enforced):

- **Stdlib JSON-RPC only.** No ``mcp`` / ``fastmcp`` dependency is added; the
  wire protocol is ~200 lines and the surface stays reviewable. The same tool
  set is served over stdio (local agents) and streamable HTTP (remote agents).
- **The bridge stays thin.** Every tool is a bounded wrapper over the existing
  pure Forge functions (``inspect_changes``, ``scan_changes``, ``run_pipeline``,
  ``run_review``, ``BlacksmithOps``, ``build_from_spec``, ...). No new verdict
  logic lives here: a PASS from MCP is a PASS from the same pipeline.
- **Fail closed on authority.** The HTTP transport requires a bearer token
  configured out-of-band (``AGENCY_MCP_TOKEN``); no token, no server. stdio has
  no auth by nature of the transport (the caller already owns this process).
- **Never authorizes merge/deploy/release.** Reports always carry the Forge
  caveats, and ``forge_ship`` is not exposed.
- **Bounded.** Task/spec text is capped, changed paths are capped, one job per
  request, and every mutating call carries the cost of the real runner it wraps.

Caveats are data: each response repeats the applicable caveat list so a caller
cannot mistake a PASS for a release authorization.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import threading
from datetime import date, datetime, time
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agency.forge.external_agent import DEFAULT_TIMEOUT_S, MAX_AGENT_TIMEOUT_S

if TYPE_CHECKING:
    from fastapi import Request as _McpRequest
    from fastapi.responses import JSONResponse as _McpJSONResponse

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "agency-forge"
SERVER_VERSION = "0.3.0"

MAX_TEXT_CHARS = 24_000
MAX_PATHS = 200
MAX_TOOL_NAME_CHARS = 96

_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

CAVEATS = (
    "tests_not_run",
    "security_review_not_run",
    "release_not_authorized",
)

# The approval surface only records a human decision. It never authorizes a
# merge, deploy or release, and an approved job is never auto-shipped.
APPROVAL_CAVEATS = (
    "no_auto_merge",
    "no_merge_authorized",
    "no_release_authorized",
    "release_not_authorized",
)

REMOTE_OPS_ENV = "AGENCY_FORGE_ENABLE_REMOTE_OPS"
CALIBRATION_FILE_ENV = "AGENCY_FORGE_CALIBRATION_FILE"
DEFAULT_CALIBRATION_FILE = "data/forge_calibration_v2_result.json"


def _remote_ops_enabled() -> bool:
    return os.environ.get(REMOTE_OPS_ENV, "").strip() == "1"


def _calibration_state() -> dict[str, Any]:
    """Read the recorded AI-quorum calibration evidence; never self-certify."""
    path = Path(os.environ.get(CALIBRATION_FILE_ENV, DEFAULT_CALIBRATION_FILE))
    if not path.is_absolute():
        repo_root = Path(__file__).resolve().parents[3]
        candidate = repo_root / path
        if candidate.is_file():
            path = candidate
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"calibrated": False}
    judges = data.get("judges") or []
    bar = float(data.get("bar", 0.75))
    minimum = int(data.get("min_labels", 20))
    ok = bool(
        data.get("status") == "ai_quorum_calibrated"
        and len(judges) >= 2
        and all(
            float(j.get("agreement", 0)) >= bar and int(j.get("labeled", 0)) >= minimum
            for j in judges
        )
        and float(data.get("inter_judge_agreement", 0)) >= bar
    )
    return {
        "calibrated": ok,
        "kind": data.get("kind", ""),
        "judges": [j.get("judge") for j in judges],
        "inter_judge_agreement": data.get("inter_judge_agreement"),
    }


def _review_caveats(calibration: dict[str, Any]) -> list[str]:
    # Owner waived the human-labeling requirement on 2026-11-26 after the
    # two-model quorum agreed. Keep the honest AI-quorum marker, drop the
    # human-pending warning.
    if calibration["calibrated"]:
        return ["ai_quorum_calibrated"]
    return ["reviewer_calibration_pending"]


def _head_sha(root: Path) -> str:
    """Read HEAD without a subprocess, so the file stays free of shell calls."""
    git_dir = root / ".git"
    if git_dir.is_file():
        try:
            pointer = git_dir.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        if not pointer.startswith("gitdir:"):
            return ""
        git_dir = Path(pointer.split(":", 1)[1].strip())
    head_file = git_dir / "HEAD"
    try:
        content = head_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if content.startswith("ref:"):
        ref = content.split(":", 1)[1].strip()
        try:
            return (git_dir / ref).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return content


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return max(low, min(high, value))


def _env_float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return max(low, min(high, value))


class McpError(Exception):
    """A JSON-RPC error with a stable public code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _err(code: int, message: str) -> McpError:
    return McpError(code, message)


# --------------------------------------------------------------------------- #
# Tool definitions (name, description, JSON Schema)
# --------------------------------------------------------------------------- #


class ToolDef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if _TOOL_NAME_RE.match(value) is None:
            raise ValueError(f"invalid MCP tool name {value!r}")
        return value


def _text_field(max_chars: int = MAX_TEXT_CHARS, required: bool = True) -> dict[str, Any]:
    field_schema: dict[str, Any] = {"type": "string", "maxLength": max_chars}
    return field_schema


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


def _paths_prop() -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string", "maxLength": 512},
        "maxItems": MAX_PATHS,
    }


def _expand_changed_paths(root: Path, raw_paths: list[str], manifest: str = "") -> list[str]:
    """Expand bounded repository-relative directories, globs and manifest lines."""

    root = root.resolve()
    ignored = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}
    expanded: set[str] = set()

    def add(candidate: Path) -> None:
        resolved = candidate.resolve()
        if resolved == root or root not in resolved.parents or candidate.is_symlink():
            return
        if candidate.is_file():
            expanded.add(candidate.relative_to(root).as_posix())

    def walk(directory: Path) -> None:
        for candidate in directory.rglob("*"):
            if any(part in ignored for part in candidate.relative_to(directory).parts):
                continue
            add(candidate)
            if len(expanded) > 5000:
                raise _err(-32602, "changed_paths expansion exceeds 5000 files")

    entries = list(raw_paths)
    if manifest:
        manifest_path = root / manifest
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise _err(-32602, "path_manifest must name a regular file under root")
        try:
            lines = manifest_path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise _err(-32602, "path_manifest is unreadable") from exc
        entries.extend(
            line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")
        )
    for raw in entries:
        normalized = raw.replace("\\", "/")
        if (
            not normalized
            or normalized.startswith("/")
            or ":" in normalized
            or "\x00" in normalized
            or any(part in {"", ".", ".."} for part in normalized.split("/"))
        ):
            raise _err(-32602, "changed_paths must be repository-relative")
        candidate = root / normalized
        if any(char in normalized for char in "*?["):
            for match in root.glob(normalized):
                add(match)
        elif candidate.is_dir():
            walk(candidate)
        else:
            add(candidate)
    if not expanded:
        raise _err(-32602, "changed_paths matched no regular files")
    return sorted(expanded)


TOOL_DEFS: tuple[ToolDef, ...] = (
    ToolDef(
        name="forge_status",
        description=(
            "Read-only queue picture from the Blacksmith Forge job database "
            "(job counts by state, blocked jobs, recent jobs). No authority."
        ),
        input_schema=_schema({"db": {"type": "string"}}, ["db"]),
    ),
    ToolDef(
        name="forge_inspect",
        description=(
            "Read-only file inventory gate: syntax-check the changed Python files "
            "under a repository root and return PASS/FAIL plus per-file records. "
            "Never executes the code."
        ),
        input_schema=_schema(
            {"root": {"type": "string"}, "changed_paths": _paths_prop()}, ["root", "changed_paths"]
        ),
    ),
    ToolDef(
        name="forge_security_scan",
        description=(
            "Read-only heuristic security scan over changed paths (eval/exec, "
            "subprocess, pickle, hardcoded secrets). PASS means no HIGH/CRITICAL "
            "finding; it is not a certified security review."
        ),
        input_schema=_schema(
            {"root": {"type": "string"}, "changed_paths": _paths_prop()}, ["root", "changed_paths"]
        ),
    ),
    ToolDef(
        name="forge_run_tests",
        description=(
            "Run the repository's tests in a temporary copy (never mutates the "
            "repo) with a wall-clock timeout. Returns PASS/FAIL/SKIP/ERROR/TIMEOUT."
        ),
        input_schema=_schema(
            {
                "root": {"type": "string"},
                "test_paths": _paths_prop(),
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300},
            },
            ["root"],
        ),
    ),
    ToolDef(
        name="forge_review",
        description=(
            "Review the changed diff: deterministic heuristics plus, when an LLM "
            "provider is configured, an LLM judge with the diff in context. "
            "Returns findings, score and gate. Does not authorize merge."
        ),
        input_schema=_schema(
            {
                "root": {"type": "string"},
                "changed_paths": _paths_prop(),
                "use_llm": {"type": "boolean"},
                "threshold": {"type": "integer", "minimum": 0, "maximum": 5},
            },
            ["root", "changed_paths"],
        ),
    ),
    ToolDef(
        name="forge_pipeline",
        description=(
            "Compose the full Forge verdict for a change set: inspection + "
            "security + optional tests + review in one report. This is the gate "
            "an external agent should call before claiming work is done."
        ),
        input_schema=_schema(
            {
                "root": {"type": "string"},
                "changed_paths": _paths_prop(),
                "path_manifest": {"type": "string", "maxLength": 512},
                "run_tests": {"type": "boolean"},
                "run_review": {"type": "boolean"},
                "test_paths": _paths_prop(),
                "db": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 300},
            },
            ["root", "changed_paths"],
        ),
    ),
    ToolDef(
        name="forge_build",
        description=(
            "Build a spec end to end: run a coding worker in an isolated git "
            "worktree, then verify with the real Forge pipeline. Expensive and "
            "slow (minutes); prefer forge_pipeline on a change set you already "
            "have. Up to three attempts with tests enabled. Returns runtime_gate "
            "and preview_path for supported apps. Never merges or applies the patch."
        ),
        input_schema=_schema(
            {
                "repo": {"type": "string"},
                "spec": _text_field(),
                "model": {"type": "string"},
                "run_tests": {"type": "boolean"},
                "staged": {
                    "type": "boolean",
                    "description": "Run resumable design, build, tests and review. Automatic for websites and landing pages.",
                },
                "expected_files": {
                    **_paths_prop(),
                    "description": "Exact repository-relative files the worker must create or update. Missing or extra changes fail the build.",
                },
                "agent_timeout_s": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_AGENT_TIMEOUT_S,
                },
            },
            ["repo", "spec"],
        ),
    ),
    ToolDef(
        name="forge_submit_job",
        description=(
            "Submit one bounded build job to the Blacksmith queue (QUEUED). "
            "Does not dispatch it; a human or the Blacksmith loop does that."
        ),
        input_schema=_schema(
            {
                "db": {"type": "string"},
                "title": {"type": "string", "maxLength": 200},
                "task": _text_field(8000),
                "repo": {"type": "string"},
                "acceptance": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                "test_paths": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                "language": {"type": "string"},
            },
            ["db", "title", "task", "repo"],
        ),
    ),
    ToolDef(
        name="forge_get_job",
        description="Read one Forge job by id (state, attempts, verdict, caveats).",
        input_schema=_schema({"db": {"type": "string"}, "job_id": {"type": "string"}}, ["job_id"]),
    ),
    ToolDef(
        name="forge_list_reports",
        description="List stored Forge reports (pipeline / external-agent / review) by kind.",
        input_schema=_schema(
            {"db": {"type": "string"}, "kind": {"type": "string"}}, ["db", "kind"]
        ),
    ),
    ToolDef(
        name="forge_metrics",
        description="Operational metrics computed from the Forge job database (read-only).",
        input_schema=_schema({"db": {"type": "string"}}, ["db"]),
    ),
    ToolDef(
        name="forge_capabilities",
        description=(
            "Report available Forge tools, current authority limits and reviewer calibration."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolDef(
        name="forge_remote_merge",
        description=(
            "Gated fast-forward push to an allow-listed remote. Requires "
            "AGENCY_FORGE_ENABLE_REMOTE_OPS=1, a REAL passing pipeline with "
            "tests and review, a named human approver, a clean tree and an "
            "explicit execute=true. Dry run by default. Never force-pushes."
        ),
        input_schema=_schema(
            {
                "root": {"type": "string"},
                "changed_paths": _paths_prop(),
                "test_paths": _paths_prop(),
                "remote": {"type": "string", "maxLength": 200},
                "target_branch": {"type": "string", "maxLength": 200},
                "approved_by": {"type": "string", "maxLength": 120},
                "allow_remotes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 20,
                },
                "execute": {"type": "boolean"},
            },
            ["root", "changed_paths", "remote", "target_branch", "approved_by"],
        ),
    ),
    ToolDef(
        name="forge_github_release",
        description=(
            "Gated GitHub tag + release after a REAL passing pipeline. Requires "
            "AGENCY_FORGE_ENABLE_REMOTE_OPS=1, a named human approver, an "
            "allow-listed owner/repo and execute=true. Dry run by default."
        ),
        input_schema=_schema(
            {
                "root": {"type": "string"},
                "changed_paths": _paths_prop(),
                "test_paths": _paths_prop(),
                "tag": {"type": "string", "maxLength": 80},
                "repo": {"type": "string", "maxLength": 160},
                "approved_by": {"type": "string", "maxLength": 120},
                "remote": {"type": "string", "maxLength": 200},
                "title": {"type": "string", "maxLength": 200},
                "notes": {"type": "string", "maxLength": 4000},
                "execute": {"type": "boolean"},
            },
            ["root", "changed_paths", "tag", "repo", "approved_by"],
        ),
    ),
    ToolDef(
        name="forge_approvals_list",
        description=(
            "Read-only list of Forge jobs awaiting a human decision. Records no "
            "decision and grants no authority: no merge, deploy or release is "
            "authorized by listing the queue."
        ),
        input_schema=_schema({"db": {"type": "string"}}, []),
    ),
    ToolDef(
        name="forge_approval_decide",
        description=(
            "Record one named human's approve/reject decision on a job awaiting "
            "a human decision. Generic agent/bot approver names are refused. "
            "Records intent only: no merge, deploy or release is authorized and "
            "approval never auto-ships the job."
        ),
        input_schema=_schema(
            {
                "db": {"type": "string"},
                "job_id": {"type": "string", "maxLength": 200},
                "approver": {"type": "string", "maxLength": 120},
                "decision": {"type": "string", "enum": ["approve", "reject"]},
                "note": {"type": "string", "maxLength": 1000},
            },
            ["job_id", "approver", "decision"],
        ),
    ),
)

_TOOL_BY_NAME = {tool.name: tool for tool in TOOL_DEFS}


# --------------------------------------------------------------------------- #
# Dispatcher
# --------------------------------------------------------------------------- #

_SYNC_TOOLS = frozenset(
    {
        "forge_status",
        "forge_inspect",
        "forge_security_scan",
        "forge_run_tests",
        "forge_review",
        "forge_pipeline",
        "forge_build",
        "forge_submit_job",
        "forge_get_job",
        "forge_list_reports",
        "forge_metrics",
        "forge_capabilities",
        "forge_remote_merge",
        "forge_github_release",
        "forge_approvals_list",
        "forge_approval_decide",
    }
)


class McpConfig(BaseModel):
    """Configuration for the Forge MCP surface."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    token: str = ""
    default_db_dir: str = "."
    max_concurrent_calls: int = Field(
        default_factory=lambda: _env_int("AGENCY_FORGE_MCP_MAX_CONCURRENT_CALLS", 4, 1, 64)
    )
    queue_timeout_s: float = Field(
        default_factory=lambda: _env_float("AGENCY_FORGE_MCP_QUEUE_TIMEOUT_S", 30.0, 0.0, 300.0)
    )

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("token must be NUL-free")
        return value


class ForgeMcpServer:
    """JSON-RPC dispatcher for the Forge tool surface.

    Transport-agnostic: the same instance serves stdio and HTTP. Callers hand
    it a decoded ``tools/call`` params dict and get a result dict back.
    """

    def __init__(self, config: McpConfig | None = None) -> None:
        self.config = config or McpConfig()
        self._lock = threading.RLock()
        self._calls_in_flight = 0
        self._semaphore = asyncio.Semaphore(self.config.max_concurrent_calls)

    # -- discovery ---------------------------------------------------------- #

    def tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.input_schema,
            }
            for tool in TOOL_DEFS
        ]

    def server_info(self) -> dict[str, Any]:
        return {"name": SERVER_NAME, "version": SERVER_VERSION}

    def protocol_version(self) -> str:
        return PROTOCOL_VERSION

    # -- dispatch ----------------------------------------------------------- #

    async def handle(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC message; returns a response dict or None for notifications."""
        if not isinstance(payload, dict):
            raise _err(-32600, "invalid request")
        rpc_id = payload.get("id")
        method = payload.get("method")
        if not isinstance(method, str) or not method:
            raise _err(-32600, "invalid request")
        params = payload.get("params")
        if params is not None and not isinstance(params, dict):
            raise _err(-32600, "invalid params")
        params = params or {}

        result: dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": self.server_info(),
            }
        elif method == "notifications/initialized":
            return None
        elif method == "tools/list":
            result = {"tools": self.tools()}
        elif method == "tools/call":
            result = await self._call_tool(params)
        elif method == "ping":
            result = {}
        else:
            raise _err(-32601, f"method not found: {method}")

        if rpc_id is None:
            return None
        return {"jsonrpc": "2.0", "id": rpc_id, "result": result}

    async def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str) or name not in _TOOL_BY_NAME:
            raise _err(-32602, f"unknown tool: {name!r}")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _err(-32602, "arguments must be an object")
        tool = _TOOL_BY_NAME[name]
        _validate_args(tool, arguments)

        if self.config.queue_timeout_s <= 0:
            if self._semaphore.locked():
                raise _err(-32000, "queue full: too many concurrent calls")
            await self._semaphore.acquire()
        else:
            try:
                await asyncio.wait_for(
                    self._semaphore.acquire(), timeout=self.config.queue_timeout_s
                )
            except TimeoutError:
                raise _err(-32000, "queue full: too many concurrent calls")
        try:
            if name in _SYNC_TOOLS:
                output = await asyncio.to_thread(self._run_tool, name, arguments)
            else:  # pragma: no cover - defensive
                output = self._run_tool(name, arguments)
        finally:
            self._semaphore.release()

        return {
            "content": [{"type": "text", "text": _dumps(output)}],
            "structuredContent": _sanitize(output),
            "isError": bool(output.get("ok") is False),
        }

    # -- implementations ---------------------------------------------------- #

    def _run_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke one tool handler; a failure becomes ``ok=False`` tool content.

        A handler that raises (bad root, relative path, missing config) must not
        leak a traceback to an MCP client and must not abort the session: MCP
        models a failing tool as a normal response with ``isError: true``. The
        exception class is named for diagnosis; the message never carries
        internals.
        """
        handler = getattr(self, f"_t_{name}")
        with self._lock:
            self._calls_in_flight += 1
        try:
            return dict(handler(arguments))
        except Exception as exc:  # noqa: BLE001 - fail closed, never leak internals
            return {
                "ok": False,
                "error": f"{name} failed: {type(exc).__name__}",
                "caveats": ["call_failed"],
            }
        finally:
            with self._lock:
                self._calls_in_flight -= 1

    @staticmethod
    def _abs(path: str, *, field: str) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise _err(-32602, f"{field} must be an absolute path")
        return candidate

    def _t_forge_status(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.orchestration import BlacksmithOps

        db = Path(args["db"])
        if not db.is_file():
            return {"ok": False, "error": "db_not_found"}
        ops = BlacksmithOps(db)
        try:
            status = ops.status()
        finally:
            ops.close()
        return {"ok": True, "status": status.model_dump(mode="python"), "caveats": list(CAVEATS)}

    def _t_forge_inspect(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.inspection import inspect_changes

        root = self._abs(str(args["root"]), field="root")
        paths = [str(p) for p in args["changed_paths"]]
        report = inspect_changes(root, paths)
        return {"ok": report.gate == "PASS", "report": report.model_dump(mode="python")}

    def _t_forge_security_scan(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.security_scan import scan_changes

        root = self._abs(str(args["root"]), field="root")
        paths = [str(p) for p in args["changed_paths"]]
        report = scan_changes(root, paths)
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "caveats": ["heuristic_only", "not_a_certified_review"],
        }

    def _t_forge_run_tests(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.test_runner import run_tests

        root = self._abs(str(args["root"]), field="root")
        paths = [str(p) for p in args.get("test_paths", [])]
        timeout_s = int(args.get("timeout_s", 120))
        report = run_tests(root, paths, timeout_s=timeout_s)
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "caveats": ["bounded_isolated_run", "not_full_ci"],
        }

    def _t_forge_review(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.reviewer import run_review

        root = self._abs(str(args["root"]), field="root")
        paths = [str(p) for p in args["changed_paths"]]
        use_llm = bool(args.get("use_llm", True))
        threshold = int(args.get("threshold", 4))
        report = run_review(root, paths, use_llm=use_llm, threshold=threshold)
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "caveats": _review_caveats(_calibration_state()),
        }

    def _t_forge_pipeline(self, args: dict[str, Any]) -> dict[str, Any]:
        from concurrent.futures import ThreadPoolExecutor, wait

        from agency.forge.pipeline import ForgePipelineStore, run_pipeline

        root = self._abs(str(args["root"]), field="root")
        paths = _expand_changed_paths(
            root,
            [str(p) for p in args["changed_paths"]],
            str(args.get("path_manifest", "")),
        )
        db = str(args.get("db") or "")
        timeout_s = int(args.get("timeout_s", 0))

        def _run() -> Any:
            # A caller deadline does not stop a running thread. Keep the store
            # alive until the worker has finished writing its report.
            store = ForgePipelineStore(db) if db else None
            try:
                return run_pipeline(
                    root,
                    paths,
                    run_tests_flag=bool(args.get("run_tests", False)),
                    test_paths=[str(p) for p in args.get("test_paths", [])],
                    run_review_flag=bool(args.get("run_review", True)),
                    store=store,
                )
            finally:
                if store is not None:
                    store.close()

        if timeout_s > 0:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                future = pool.submit(_run)
                if not wait([future], timeout=timeout_s).done:
                    return {
                        "ok": False,
                        "error": "pipeline_timeout",
                        "caveats": [
                            "pipeline_timeout",
                            "worker_may_still_be_running",
                            "release_not_authorized",
                        ],
                    }
                report = future.result()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
        else:
            report = _run()
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "checks": report.checks,
            "missing_evidence": list(report.missing_evidence),
            "caveats": list(report.caveats),
        }

    def _t_forge_build(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.worker_command import worker_preflight
        from agency.tui.forge_app import BUILD_BRANCH, build_from_spec

        repo = self._abs(str(args["repo"]), field="repo")
        spec = str(args["spec"])
        agent_timeout_s = args.get("agent_timeout_s", DEFAULT_TIMEOUT_S)
        # Dispatch can bypass schema validation, and bool is an int subclass:
        # reject anything that is not exactly a bounded int before any launch.
        if type(agent_timeout_s) is not int or not 1 <= agent_timeout_s <= MAX_AGENT_TIMEOUT_S:
            raise _err(
                -32602,
                f"forge_build.agent_timeout_s must be an integer in [1, {MAX_AGENT_TIMEOUT_S}]",
            )
        paths = args.get("expected_files", [])
        if (
            not isinstance(paths, list)
            or len(paths) > MAX_PATHS
            or any(
                not isinstance(path, str)
                or len(path) > 512
                or not path.strip()
                or ":" in path
                or "\x00" in path
                or any(part in ("", ".", "..") for part in path.replace("\\", "/").split("/"))
                for path in paths
            )
        ):
            raise _err(-32602, "expected_files must contain repository-relative file paths")
        if "staged" in args and type(args["staged"]) is not bool:
            raise _err(-32602, "staged must be boolean")
        run_tests = bool(args.get("run_tests", True))
        staged = args.get("staged")
        if staged is None:
            staged = re.search(
                r"\b(?:landing[- ]page|website|design\s*(?:and|then|→|->)\s*build)\b",
                spec,
                re.IGNORECASE,
            )
        if staged and not run_tests:
            return {
                "ok": False,
                "error": "invalid_request",
                "detail": "Staged builds require tests",
                "caveats": ["call_failed", "release_not_authorized"],
            }
        result = build_from_spec(
            repo,
            spec,
            model=str(args.get("model", "")) or None,
            run_tests_flag=run_tests,
            agent_timeout_s=agent_timeout_s,
            expected_files=tuple(paths),
            **({"staged": args["staged"]} if "staged" in args else {}),
            worker_probe=worker_preflight,
        )
        caveats = ["release_not_authorized"]
        if result.tests_gate not in ("PASS", "FAIL"):
            caveats.insert(0, "tests_not_run")
        if result.security_gate not in ("PASS", "FAIL"):
            caveats.insert(0, "security_review_not_run")
        return {
            "ok": result.gate == "PASS",
            "build": result.model_dump(mode="python"),
            "branch": BUILD_BRANCH,
            "caveats": caveats,
        }

    def _t_forge_submit_job(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.orchestration import make_blacksmith_ops

        db = str(args["db"])
        ops = make_blacksmith_ops(db)
        try:
            job = ops.submit(
                str(args["title"]),
                str(args["task"]),
                str(args["repo"]),
                acceptance=tuple(str(a) for a in args.get("acceptance", ())),
                test_paths=tuple(str(t) for t in args.get("test_paths", ())),
                language=str(args.get("language", "")),
            )
        finally:
            ops.close()
        return {
            "ok": True,
            "job": job.model_dump(mode="python"),
            "caveats": ["queued_not_dispatched"],
        }

    def _t_forge_get_job(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.orchestration import BlacksmithOps

        db = str(args.get("db") or "")
        job_id = str(args["job_id"])
        ops = BlacksmithOps(db) if db else BlacksmithOps(":memory:")
        try:
            job = ops.get(job_id)
        except KeyError:
            return {"ok": False, "error": f"unknown job {job_id!r}"}
        finally:
            ops.close()
        return {"ok": True, "job": job.model_dump(mode="python")}

    def _t_forge_list_reports(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = str(args["kind"])
        db = str(args["db"])
        loaders = {
            "pipeline": ("agency.forge.pipeline", "ForgePipelineStore"),
            "external_agent": ("agency.forge.external_agent", "ExternalAgentStore"),
            "review": ("agency.forge.reviewer", "ReviewStore"),
        }
        if kind not in loaders:
            raise _err(-32602, f"kind must be one of {sorted(loaders)}")
        import importlib

        module_name, class_name = loaders[kind]
        store_cls = getattr(importlib.import_module(module_name), class_name)
        store = store_cls(db)
        try:
            rows = store.list_reports()
        finally:
            store.close()
        return {
            "ok": True,
            "reports": [row.model_dump(mode="python") for row in rows][:50],
            "count": len(rows),
        }

    def _t_forge_metrics(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.metrics import compute_metrics

        db = Path(args["db"])
        if not db.is_file():
            return {"ok": False, "error": "db_not_found"}
        metrics = compute_metrics(db)
        return {"ok": True, "metrics": metrics.model_dump(mode="python")}

    def _t_forge_approvals_list(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.approvals import list_briefs
        from agency.forge.orchestration import BlacksmithOps

        db = str(args.get("db") or "")
        ops = BlacksmithOps(db) if db else BlacksmithOps(":memory:")
        try:
            briefs = list_briefs(ops)
        finally:
            ops.close()
        return {
            "ok": True,
            "briefs": [brief.model_dump(mode="python") for brief in briefs],
            "count": len(briefs),
            "caveats": list(APPROVAL_CAVEATS),
        }

    def _t_forge_approval_decide(self, args: dict[str, Any]) -> dict[str, Any]:
        from agency.forge.approvals import ApprovalError, decide
        from agency.forge.orchestration import make_blacksmith_ops

        db = str(args.get("db") or "")
        ops = make_blacksmith_ops(db) if db else make_blacksmith_ops(":memory:")
        try:
            record = decide(
                ops,
                str(args["job_id"]),
                str(args["approver"]),
                str(args["decision"]),
                note=str(args.get("note", "")),
            )
        except ApprovalError as exc:
            # A refused decision is a normal, explicit result — never a partial
            # state change and never an implicit approval.
            return {"ok": False, "error": str(exc), "caveats": list(APPROVAL_CAVEATS)}
        finally:
            ops.close()
        return {
            "ok": True,
            "record": record.model_dump(mode="python"),
            "caveats": list(APPROVAL_CAVEATS),
        }

    def _t_forge_capabilities(self, args: dict[str, Any]) -> dict[str, Any]:
        calibration = _calibration_state()
        return {
            "ok": True,
            "server": self.server_info(),
            "protocol": PROTOCOL_VERSION,
            "tools": [tool.name for tool in TOOL_DEFS],
            "limits": {
                "max_text_chars": MAX_TEXT_CHARS,
                "max_paths": MAX_PATHS,
                "max_test_timeout_s": 300,
                "max_concurrent_calls": self.config.max_concurrent_calls,
            },
            "authority": {
                "merge": "approval_gated_remote_push"
                if _remote_ops_enabled()
                else "not_authorized",
                "deploy": "not_authorized",
                "release": (
                    "approval_gated_github_release" if _remote_ops_enabled() else "not_authorized"
                ),
                "ship_exposed": False,
                "remote_merge_exposed": True,
                "github_release_exposed": True,
                "remote_ops_enabled": _remote_ops_enabled(),
            },
            "calibration": calibration,
            "caveats": list(CAVEATS) + _review_caveats(calibration),
        }

    def _gated_pipeline(
        self, args: dict[str, Any]
    ) -> tuple[Any, dict[str, str], str, dict[str, Any] | None, tuple[str, ...]]:
        """Run the REAL pipeline; never trust caller-declared gate values."""
        from agency.forge.pipeline import run_pipeline

        root = self._abs(str(args["root"]), field="root")
        paths = [str(p) for p in args.get("changed_paths", [])]
        test_paths = [str(p) for p in args.get("test_paths", [])]
        if not paths or not test_paths:
            return (
                None,
                {},
                "",
                {
                    "ok": False,
                    "error": "changed_paths and test_paths are required for a gated operation",
                    "caveats": ["no_verified_gate_evidence"],
                    # Nothing ran, so every required check is explicitly absent.
                    "missing_evidence": ["inspection", "security_scan", "tests", "review"],
                },
                ("inspection", "security_scan", "tests", "review"),
            )
        report = run_pipeline(
            root,
            paths,
            run_tests_flag=True,
            test_paths=test_paths,
            run_review_flag=True,
        )
        gates = {
            "pipeline": str(report.gate).upper(),
            "security": str(report.security.gate).upper(),
            "tests": str(report.tests.gate).upper() if report.tests is not None else "FAIL",
            "review": str(report.review.gate).upper() if report.review is not None else "FAIL",
        }
        sha = _head_sha(root)
        return root, gates, sha, None, report.missing_evidence

    def _t_forge_remote_merge(self, args: dict[str, Any]) -> dict[str, Any]:
        if not _remote_ops_enabled():
            return {
                "ok": False,
                "error": f"remote operations disabled; set {REMOTE_OPS_ENV}=1",
                "caveats": ["remote_ops_disabled"],
            }
        from agency.forge.remote_merge import plan_remote_merge

        root, gates, _sha, problem, missing = self._gated_pipeline(args)
        if problem is not None:
            return problem
        execute = bool(args.get("execute", False))
        report = plan_remote_merge(
            root,
            str(args["remote"]),
            str(args["target_branch"]),
            gates=gates,
            approved_by=str(args["approved_by"]),
            execute=execute,
            dry_run=not execute,
            allow_remotes=[str(p) for p in args.get("allow_remotes", [])],
            changed_paths=[str(p) for p in args.get("changed_paths", [])],
        )
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "missing_evidence": list(missing),
            "caveats": list(report.caveats),
        }

    def _t_forge_github_release(self, args: dict[str, Any]) -> dict[str, Any]:
        if not _remote_ops_enabled():
            return {
                "ok": False,
                "error": f"remote operations disabled; set {REMOTE_OPS_ENV}=1",
                "caveats": ["remote_ops_disabled"],
            }
        from agency.forge.github_release import plan_github_release

        root, gates, sha, problem, missing = self._gated_pipeline(args)
        if problem is not None:
            return problem
        execute = bool(args.get("execute", False))
        report = plan_github_release(
            root,
            str(args["tag"]),
            gates=gates,
            approved_by=str(args["approved_by"]),
            remote=str(args.get("remote") or "origin"),
            repo=str(args["repo"]),
            dry_run=not execute,
            sha=sha,
            title=str(args.get("title") or ""),
            notes=str(args.get("notes") or ""),
        )
        return {
            "ok": report.gate == "PASS",
            "report": report.model_dump(mode="python"),
            "missing_evidence": list(missing),
            "caveats": list(report.caveats),
        }


# --------------------------------------------------------------------------- #
# Argument validation (bounded, fail-closed)
# --------------------------------------------------------------------------- #


def _validate_args(tool: ToolDef, args: dict[str, Any]) -> None:
    schema = tool.input_schema
    allowed = set(schema.get("properties", {}))
    missing = [key for key in schema.get("required", []) if key not in args]
    extra = sorted(set(args) - allowed)
    if missing:
        raise _err(-32602, f"missing required argument(s): {', '.join(missing)}")
    if extra:
        raise _err(-32602, f"unexpected argument(s): {', '.join(extra)}")
    for key, value in args.items():
        spec = schema.get("properties", {}).get(key, {})
        _check_type(tool.name, key, value, spec)


def _check_type(tool_name: str, key: str, value: Any, spec: dict[str, Any]) -> None:
    expected = spec.get("type")
    if expected == "string":
        if not isinstance(value, str):
            raise _err(-32602, f"{tool_name}.{key} must be a string")
        max_chars = spec.get("maxLength")
        if isinstance(max_chars, int) and len(value) > max_chars:
            raise _err(-32602, f"{tool_name}.{key} exceeds {max_chars} characters")
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise _err(-32602, f"{tool_name}.{key} must be an integer")
        if "minimum" in spec and value < spec["minimum"]:
            raise _err(-32602, f"{tool_name}.{key} below minimum")
        if "maximum" in spec and value > spec["maximum"]:
            raise _err(-32602, f"{tool_name}.{key} above maximum")
    elif expected == "boolean":
        if type(value) is not bool:
            raise _err(-32602, f"{tool_name}.{key} must be a boolean")
    elif expected == "array":
        if not isinstance(value, list):
            raise _err(-32602, f"{tool_name}.{key} must be an array")
        max_items = spec.get("maxItems")
        if isinstance(max_items, int) and len(value) > max_items:
            raise _err(-32602, f"{tool_name}.{key} exceeds {max_items} items")
        item_spec = spec.get("items", {})
        for index, item in enumerate(value):
            _check_type(tool_name, f"{key}[{index}]", item, item_spec)
    elif expected == "object" and not isinstance(value, dict):
        raise _err(-32602, f"{tool_name}.{key} must be an object")


# --------------------------------------------------------------------------- #
# Transports
# --------------------------------------------------------------------------- #


def _load_token() -> str:
    token = os.environ.get("AGENCY_MCP_TOKEN", "")
    if not token:
        token_path = os.environ.get("AGENCY_MCP_TOKEN_FILE", "")
        if token_path:
            try:
                token = Path(token_path).read_text(encoding="utf-8").strip()
            except OSError:
                token = ""
    return token


def _json_default(value: Any) -> str | list[str] | dict[str, Any]:
    """Serialize pydantic/Forge report values (datetimes, enums, models, sets).

    Plain ``json.dumps`` cannot encode the datetimes and nested models inside a
    Forge report; this is used as the encoder's ``default`` hook so the same
    ``structuredContent`` is both JSON-safe and byte-identical to its text form.
    """
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return dict(value.model_dump(mode="python"))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(str(item) for item in value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=_json_default)


def _sanitize(value: Any, _depth: int = 0) -> Any:
    """Return a copy of *value* that plain ``json.dumps`` can always encode.

    The payload has already been through :func:`_dumps`; re-parsing it yields
    only JSON-native types, which is what makes the final encode safe without a
    custom ``default`` hook. Depth-bounded because reports are finite trees.
    """
    if _depth > 32:  # pragma: no cover - defensive against pathological input
        raise McpError(-32603, "payload nesting too deep")
    if isinstance(value, dict):
        return {str(key): _sanitize(item, _depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, _depth + 1) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (datetime, date, time, Path)):
        return str(value)
    return str(value)


def serve_stdio(config: McpConfig | None = None) -> int:
    """Serve MCP over stdio (one JSON-RPC message per line). Local agents only.

    structlog's default processor writes human-readable lines to STDOUT, which
    would corrupt the JSON-RPC stream. Route logs to STDERR for the lifetime of
    this server so stdout stays machine-parseable.
    """
    import structlog

    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(colors=False),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )

    server = ForgeMcpServer(config)
    for line in sys.stdin:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            _emit(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            )
            continue
        try:
            response = asyncio.run(server.handle(payload))
        except McpError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": exc.code, "message": exc.message},
            }
        except Exception as exc:  # noqa: BLE001 - a crash must become a JSON-RPC error
            response = {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32603, "message": f"internal error: {type(exc).__name__}"},
            }
        if response is not None:
            _emit(response)
    return 0


def _emit(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, default=_json_default) + "\n")
    sys.stdout.flush()


def create_http_app(config: McpConfig | None = None) -> Any:
    """Create a FastAPI app exposing the same surface over streamable HTTP.

    Requires a bearer token (``config.token`` or ``AGENCY_MCP_TOKEN``); with no
    token the factory refuses to build rather than serving unauthenticated.
    """
    import fastapi

    cfg = config or McpConfig()
    token = cfg.token or _load_token()
    if not token:
        raise RuntimeError(
            "refusing to serve Forge MCP over HTTP without AGENCY_MCP_TOKEN "
            "(set it in the environment or pass McpConfig(token=...))"
        )

    # ``from __future__ import annotations`` at module scope turns every local
    # annotation into a string resolved against this function's globals, so a
    # function-local ``from fastapi import Request`` never reaches FastAPI's
    # resolver and the request parameter is misread as a query param. Bind the
    # real classes to module-level aliases instead.
    globals()["_McpRequest"] = fastapi.Request
    globals()["_McpJSONResponse"] = fastapi.responses.JSONResponse
    json_response = fastapi.responses.JSONResponse

    server = ForgeMcpServer(cfg)
    app = fastapi.FastAPI(title=SERVER_NAME, version=SERVER_VERSION)

    @app.post("/mcp")
    async def mcp_endpoint(request: _McpRequest) -> _McpJSONResponse:
        # The body is read manually (not as a typed parameter) so a malformed or
        # oversized request is answered with our JSON-RPC error, never FastAPI's
        # default 422 validation page.
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth, f"Bearer {token}"):
            return json_response(status_code=401, content={"error": "unauthorized"})
        raw = await request.body()
        if len(raw) > 64 * 1024:
            return json_response(
                status_code=413,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "payload too large"},
                },
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            return json_response(
                status_code=400,
                content={
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                },
            )
        try:
            response = await server.handle(payload)
        except McpError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": exc.code, "message": exc.message},
            }
        except Exception as exc:  # noqa: BLE001
            response = {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32603, "message": f"internal error: {type(exc).__name__}"},
            }
        return json_response(content=response if response is not None else {})

    @app.get("/health")
    async def health() -> _McpJSONResponse:
        return json_response(
            content={"ok": True, "server": server.server_info(), "tools": len(TOOL_DEFS)}
        )

    return app


__all__ = [
    "CAVEATS",
    "MAX_PATHS",
    "MAX_TEXT_CHARS",
    "PROTOCOL_VERSION",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_DEFS",
    "ForgeMcpServer",
    "McpConfig",
    "McpError",
    "create_http_app",
    "serve_stdio",
]
