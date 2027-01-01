"""Agency command-line interface.

The CLI is a thin, human-friendly client over the Agency HTTP API
(:mod:`agency.api.server`). Every command that needs server data performs a
single HTTP call and renders the result with Rich.

Command surface
---------------
* ``agency start`` / ``agency stop`` / ``agency status`` — server lifecycle.
* ``agency agent list`` / ``agency agent create`` — identity management.
* ``agency agent request`` — request a governed agent from a purpose.
* ``agency task create`` / ``agency task list`` — work management.
* ``agency memory search`` — full-text memory lookup.
* ``agency evidence list`` — filtered finding browser.
* ``agency risk report`` — risk vector + category for one finding.

Environment
-----------
AGENCY_SERVER_URL:
    Default server base URL (overridden by ``--server-url`` / ``-u``).
AGENCY_API_TOKEN:
    Optional bearer token sent as ``Authorization`` header.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from typing import Annotated, Any, NoReturn

import httpx
import structlog
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agency.autonomy.loop_driver import LoopConfig, LoopDriver
from agency.autonomy.loop_gates import ForgeGateRunner
from agency.autonomy.loop_queue import load_queue
from agency.autonomy.loop_state import LoopBudgets, LoopStore
from agency.autonomy.loop_workers import (
    ClaudeCodeWorker,
    CodexWorker,
    CursorWorker,
    ExternalWorker,
    HermesWorker,
    OpencodeWorker,
    PiWorker,
    striker_label,
)
from agency.core.daemon import stop_daemon
from agency.core.loopback import LOOPBACK_BIND_ERROR, require_loopback_bind_host
from agency.forge.external_agent import run_external_agent
from agency.forge.tool_catalog import get_tool, is_available, list_tools
from agency.forge.worker_command import build_worker_command

log = structlog.get_logger(__name__)

console = Console()
err_console = Console(stderr=True)

app: typer.Typer = typer.Typer(
    name="agency",
    help="Security-first autonomous agent system.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

agent_app = typer.Typer(help="Manage agent identities.", no_args_is_help=True)
task_app = typer.Typer(help="Create and inspect tasks.", no_args_is_help=True)
memory_app = typer.Typer(help="Search agent memory.", no_args_is_help=True)
evidence_app = typer.Typer(help="Browse evidence findings.", no_args_is_help=True)
risk_app = typer.Typer(help="Inspect risk assessments.", no_args_is_help=True)

forge_app = typer.Typer(help="Run governed coding-agent tasks.", no_args_is_help=True)

loop_app = typer.Typer(
    help="Run the deterministic autonomous loop (Ralph-style).", no_args_is_help=True
)

bridge_app = typer.Typer(help="Inspect and execute external bridges.", no_args_is_help=True)

governance_app = typer.Typer(help="Governance proposals and votes.", no_args_is_help=True)

capability_app = typer.Typer(help="Manage local versioned capabilities.", no_args_is_help=True)
app.add_typer(capability_app, name="capability")
app.add_typer(agent_app, name="agent")
app.add_typer(task_app, name="task")
app.add_typer(memory_app, name="memory")
app.add_typer(evidence_app, name="evidence")
app.add_typer(risk_app, name="risk")
app.add_typer(forge_app, name="forge")
app.add_typer(loop_app, name="loop")
app.add_typer(bridge_app, name="bridge")
app.add_typer(governance_app, name="governance")

DEFAULT_SERVER_URL = os.environ.get("AGENCY_SERVER_URL", "http://127.0.0.1:8000")
PID_FILE = Path(os.environ.get("AGENCY_PID_FILE", str(Path.home() / ".theagency" / "agency.pid")))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _server_url(value: str | None = None) -> str:
    base = (value or os.environ.get("AGENCY_SERVER_URL", DEFAULT_SERVER_URL)).rstrip("/")
    return base


def _headers(token: str | None = None) -> dict[str, str]:
    value = token or os.environ.get("AGENCY_API_TOKEN")
    if value:
        return {"Authorization": f"Bearer {value}"}
    return {}


def _client(
    base: str, timeout: float = 15.0, headers: dict[str, str] | None = None
) -> httpx.Client:
    return httpx.Client(base_url=base, timeout=timeout, headers=headers or _headers())


def _fail(message: str, *, code: int = 1) -> NoReturn:
    err_console.print(f"[bold red]Error:[/bold red] {message}")
    raise typer.Exit(code)


def _handle_response(response: httpx.Response) -> Any:
    try:
        payload = response.json() if response.content else None
    except ValueError:
        payload = response.text
    if response.is_error:
        detail: str
        if isinstance(payload, dict):
            detail = str(payload.get("detail", response.text))
        else:
            detail = str(payload or response.text)
        _fail(f"server returned {response.status_code}: {detail}")
    return payload


def _print_json(data: Any) -> None:
    # ``--json`` is the machine-readable contract: plain JSON on stdout, no
    # Rich decoration, so `| python -c "import json;json.load(sys.stdin)"` works.
    print(json.dumps(data, default=str, indent=2))


def _table(title: str, columns: list[str]) -> Table:
    table = Table(title=title, show_lines=False, header_style="bold cyan")
    for column in columns:
        table.add_column(column, overflow="fold")
    return table


# --------------------------------------------------------------------------- #
# Server lifecycle: start / stop / status
# --------------------------------------------------------------------------- #


@app.command("start")
def start(
    host: str = typer.Option("127.0.0.1", "--host", help="Interface to bind."),
    port: int = typer.Option(8000, "--port", help="Port to bind."),
    reload: bool = typer.Option(False, "--reload/--no-reload", help="Enable uvicorn auto-reload."),
    daemon: bool = typer.Option(False, "--daemon/--foreground", help="Run detached in background."),
    log_level: str = typer.Option("info", "--log-level", help="Uvicorn log level."),
    workers: int = typer.Option(1, "--workers", min=1, help="Uvicorn worker processes."),
    tls_certfile: Path | None = typer.Option(None, "--tls-certfile", help="TLS certificate chain."),  # noqa: B008
    tls_keyfile: Path | None = typer.Option(None, "--tls-keyfile", help="TLS private key."),  # noqa: B008
) -> None:
    """Launch the Agency API server."""
    try:
        host = require_loopback_bind_host(host)
    except ValueError:
        _fail(LOOPBACK_BIND_ERROR)
    # Deferred import: butler.cli must not be pulled in at module load.
    from agency.butler.cli import tls_kwargs

    try:
        tls = tls_kwargs(tls_certfile, tls_keyfile)  # fail closed before any spawn
    except ValueError as exc:
        _fail(str(exc))
        return
    tls_files = (
        ("--tls-certfile", tls.get("ssl_certfile")),
        ("--tls-keyfile", tls.get("ssl_keyfile")),
    )
    for flag, value in tls_files:
        if value is None:
            continue
        tls_path = Path(value)
        try:
            if not tls_path.is_file():
                raise OSError(f"{flag} file not found or not readable: {tls_path}")
            with tls_path.open("rb"):
                pass
        except OSError as exc:
            _fail(str(exc))
            return
    scheme = "https" if tls else "http"
    if daemon:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "agency.api.server:app",
            "--host",
            host,
            "--port",
            str(port),
            "--log-level",
            log_level,
            "--workers",
            str(workers),
        ]
        if reload:
            cmd.append("--reload")
        for flag in ("--tls-certfile", "--tls-keyfile"):
            value = tls.get(flag.replace("--tls-", "ssl_"))
            if value is not None:
                cmd.extend([flag, value])
        log.info("agency.start.daemon", host=host, port=port, tls=bool(tls))
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        console.print(
            f"[green]Agency server starting[/green] (pid {proc.pid}) on {scheme}://{host}:{port}"
        )
        return

    console.print(
        f"[green]Starting Agency server[/green] on {scheme}://{host}:{port} (Ctrl+C to stop)"
    )
    log.info("agency.start.foreground", host=host, port=port, reload=reload, tls=bool(tls))
    try:
        import uvicorn

        uvicorn.run(
            "agency.api.server:app",
            host=host,
            port=port,
            reload=reload,
            log_level=log_level,
            workers=workers,
            **tls,
        )
    except ImportError:
        _fail("uvicorn is not installed. Install it with: pip install 'uvicorn[standard]'")


@app.command("stop")
def stop() -> None:
    """Stop a daemonised Agency server started with ``agency start --daemon``."""
    try:
        stop_daemon(PID_FILE, "Agency server", console)
    except RuntimeError as exc:
        _fail(str(exc))


@app.command("status")
def status(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u", help="API base URL."),
    timeout: float = typer.Option(10.0, "--timeout", help="Request timeout in seconds."),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Show server health and component summary."""
    base = _server_url(server_url)
    try:
        with _client(base, timeout=timeout) as client:
            response = client.get("/v1/health")
    except httpx.ConnectError:
        _fail(f"cannot reach server at {base}; is it running? (agency start)")
        return
    payload = _handle_response(response)
    if output_json:
        _print_json(payload)
        return
    status_value = payload.get("status", "unknown") if isinstance(payload, dict) else "unknown"
    style = "green" if status_value == "ok" else "yellow"
    body = json.dumps(payload, indent=2, default=str) if isinstance(payload, dict) else str(payload)
    console.print(
        Panel(body, title=f"Agency status: [{style}]{status_value}[/{style}]", expand=False)
    )


# --------------------------------------------------------------------------- #
# Agents: agency agent list / create
# --------------------------------------------------------------------------- #


@agent_app.command("list")
def agent_list(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    domain: str | None = typer.Option(None, "--domain", "-d", help="Filter by domain."),
    include_revoked: bool = typer.Option(
        False, "--include-revoked", help="Include revoked agents."
    ),
    limit: int = typer.Option(100, "--limit", min=1, max=1000),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List registered agents."""
    base = _server_url(server_url)
    params: dict[str, Any] = {"limit": limit, "include_revoked": include_revoked}
    if domain:
        params["domain"] = domain
    with _client(base) as client:
        payload = _handle_response(client.get("/v1/agents", params=params))
    if output_json:
        _print_json(payload)
        return
    agents = payload if isinstance(payload, list) else payload.get("agents", payload)
    table = _table("Agents", ["ID", "Name", "Domain", "Trust", "Capabilities", "Revoked"])
    for item in agents or []:
        caps = item.get("capabilities", [])
        cap_names = ", ".join(c.get("name", "?") if isinstance(c, dict) else str(c) for c in caps)
        table.add_row(
            str(item.get("id", "")),
            str(item.get("name", "")),
            str(item.get("domain", "")),
            str(item.get("trust_level", "")),
            cap_names,
            str(item.get("revoked", False)),
        )
    console.print(table)
    console.print(f"[dim]{len(agents or [])} agent(s)[/dim]")


@agent_app.command("create")
def agent_create(
    name: str = typer.Option(..., "--name", "-n", help="Human-readable agent name."),
    domain: str = typer.Option("general", "--domain", "-d", help="Operational domain."),
    trust_level: str = typer.Option("unknown", "--trust", help="Trust level."),
    capability: Annotated[
        list[str] | None, typer.Option("--capability", "-c", help="Capability (repeatable).")
    ] = None,
    agent_id: str | None = typer.Option(
        None, "--id", help="Explicit agent id (default: generated)."
    ),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Register a new agent identity."""
    base = _server_url(server_url)
    body: dict[str, Any] = {
        "name": name,
        "domain": domain,
        "trust_level": trust_level,
        "capabilities": capability or [],
    }
    if agent_id:
        body["id"] = agent_id
    with _client(base) as client:
        payload = _handle_response(client.post("/v1/agents", json=body))
    if output_json:
        _print_json(payload)
        return
    console.print(
        Panel(
            f"[green]Registered agent[/green] [bold]{payload.get('id')}[/bold] ({payload.get('name')})",
            expand=False,
        )
    )


@agent_app.command("propose")
def agent_propose(
    name: str = typer.Option(..., "--name", "-n", help="Human-readable agent name."),
    domain: str = typer.Option("general", "--domain", "-d", help="Operational domain."),
    capability: Annotated[
        list[str] | None, typer.Option("--capability", "-c", help="Capability (repeatable).")
    ] = None,
    proposer: str = typer.Option("user", "--proposer", help="Proposer identity."),
    quorum: float = typer.Option(0.66, "--quorum", help="Quorum threshold (0.0-1.0)."),
    ttl: int = typer.Option(3600, "--ttl", help="Proposal TTL in seconds."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Propose a new agent via governance (requires quorum to pass)."""
    base = _server_url(server_url)
    body: dict[str, Any] = {
        "name": name,
        "domain": domain,
        "capabilities": capability or [],
        "quorum": quorum,
        "ttl": ttl,
    }
    with _client(base) as client:
        payload = _handle_response(client.post("/v1/governance/propose", json=body))
    if output_json:
        _print_json(payload)
        return
    console.print(
        Panel(
            f"[yellow]Agent proposed[/yellow] [bold]{payload.get('proposal_id', payload.get('id'))}[/bold]\n"
            f"[dim]Status: {payload.get('status', 'open')} | Quorum: {quorum} | Votes: {payload.get('vote_count', 0)}[/dim]",
            expand=False,
        )
    )


@agent_app.command("get")
def agent_get(
    agent_id: str = typer.Argument(..., help="Agent id."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Fetch one agent by id."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get(f"/v1/agents/{agent_id}"))
    if output_json:
        _print_json(payload)
        return
    agent = payload if isinstance(payload, dict) else {}
    table = _table(f"Agent — {agent_id}", ["Field", "Value"])
    for key in ("id", "name", "domain", "trust_level", "revoked"):
        table.add_row(key, str(agent.get(key, "-")))
    caps = agent.get("capabilities", [])
    cap_names = ", ".join(c.get("name", "?") if isinstance(c, dict) else str(c) for c in caps)
    table.add_row("capabilities", cap_names)
    console.print(table)


@agent_app.command("revoke")
def agent_revoke(
    agent_id: str = typer.Argument(..., help="Agent id to revoke."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Revoke an agent identity (record retained for audit)."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.delete(f"/v1/agents/{agent_id}"))
    if output_json:
        _print_json(payload)
        return
    console.print(f"[green]Revoked agent[/green] [bold]{agent_id}[/bold]")


@agent_app.command("capabilities")
def agent_capabilities(
    agent_id: str = typer.Argument(..., help="Agent id."),
    capability: Annotated[
        list[str] | None, typer.Option("--capability", "-c", help="Capability (repeatable).")
    ] = None,
    mode: str = typer.Option("merge", "--mode", help="merge or replace."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Merge or replace an agent's capability set."""
    if not capability:
        _fail("at least one --capability is required")
        return
    if mode not in ("merge", "replace"):
        _fail("--mode must be 'merge' or 'replace'")
        return
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(
            client.patch(
                f"/v1/agents/{agent_id}/capabilities",
                json={"capabilities": capability, "mode": mode},
            )
        )
    if output_json:
        _print_json(payload)
        return
    console.print(f"[green]Updated capabilities[/green] for agent [bold]{agent_id}[/bold]")
    console.print(f"[dim]mode: {mode} | capabilities: {', '.join(capability)}[/dim]")


@agent_app.command("request")
def agent_request(
    blueprint_id: str = typer.Option(
        ..., "--blueprint-id", "-b", help="Blueprint id for the new governed agent."
    ),
    name: str = typer.Option(..., "--name", "-n", help="Human-readable agent name."),
    purpose: str = typer.Option(
        ..., "--purpose", "-p", help="Free-text purpose the agent is manufactured for."
    ),
    domain: str = typer.Option(
        "general", "--domain", "-d", help="Operational domain (must be allowlisted server-side)."
    ),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Request a governed agent (server-side authorizer + domain allowlist apply)."""
    base = _server_url(server_url)
    body: dict[str, Any] = {
        "blueprint_id": blueprint_id,
        "name": name,
        "purpose": purpose,
        "domain": domain,
    }
    with _client(base, headers=_headers(token)) as client:
        payload = _handle_response(client.post("/v1/agent-requests", json=body))
    if output_json:
        _print_json(payload)
        return
    console.print(
        Panel(
            f"[green]Requested agent[/green] [bold]{payload.get('agent_id')}[/bold]\n"
            f"blueprint: {payload.get('blueprint_id')} v{payload.get('version')}\n"
            f"note: {payload.get('note', '')}",
            expand=False,
        )
    )


@agent_app.command("classify")
def agent_classify(
    blueprint_id: str = typer.Option(
        ..., "--blueprint-id", "-b", help="Legacy Factory blueprint id."
    ),
    version: str = typer.Option(..., "--version", help="Blueprint version to classify."),
    role: str = typer.Option(..., "--role", help="Approved typed role."),
    owner_id: str = typer.Option(..., "--owner", help="Owner scope for the identity."),
    evidence: str = typer.Option(..., "--evidence", help="Durable owner decision evidence."),
    parent_id: str | None = typer.Option(None, "--parent-id", help="Approved parent identity."),
    identity_source: str | None = typer.Option(
        None, "--identity-source", help="Trusted identity source."
    ),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Classify a legacy blueprint with the server-bound actor."""
    body: dict[str, Any] = {
        "blueprint_id": blueprint_id,
        "version": version,
        "role": role,
        "owner_id": owner_id,
        "evidence": evidence,
    }
    if parent_id:
        body["parent_id"] = parent_id
    if identity_source:
        body["identity_source"] = identity_source
    with _client(_server_url(server_url), headers=_headers(token)) as client:
        payload = _handle_response(client.post("/v1/agents/classify", json=body))
    if output_json:
        _print_json(payload)
        return
    console.print(
        Panel(
            f"[green]Classified blueprint[/green] [bold]{payload.get('blueprint_id')}[/bold]"
            f" v{payload.get('version')} as {payload.get('role')}",
            expand=False,
        )
    )


# --------------------------------------------------------------------------- #
# Tasks: agency task create / list
# --------------------------------------------------------------------------- #


@task_app.command("create")
def task_create(
    title: str = typer.Option(..., "--title", "-t", help="Short task title."),
    created_by: str = typer.Option(
        "",
        "--created-by",
        help="Creator id (owners only; other callers are bound to their token identity).",
    ),
    agent_id: str | None = typer.Option(
        None, "--agent", help="Registered agent that should execute the task."
    ),
    priority: int = typer.Option(0, "--priority", "-p", min=0, max=10),
    input_json: str = typer.Option("{}", "--input", "-i", help="JSON input payload."),
    parent_id: str | None = typer.Option(None, "--parent-id", help="Parent task id."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Submit a task for dispatcher execution."""
    try:
        task_input = json.loads(input_json)
    except json.JSONDecodeError as exc:
        _fail(f"invalid --input JSON: {exc}")
        return
    if not isinstance(task_input, dict):
        _fail("--input must decode to a JSON object.")
        return
    body: dict[str, Any] = {
        "title": title,
        "created_by": created_by,
        "priority": priority,
        "input": task_input,
    }
    if agent_id:
        body["agent_id"] = agent_id
    if parent_id:
        body["parent_id"] = parent_id
    base = _server_url(server_url)
    with _client(base, headers=_headers(token)) as client:
        payload = _handle_response(client.post("/v1/tasks", json=body))
    if output_json:
        _print_json(payload)
        return
    console.print(
        Panel(
            f"[green]Created task[/green] [bold]{payload.get('task_id')}[/bold]\n"
            f"title: {payload.get('title')}\nstatus: {payload.get('status')}",
            expand=False,
        )
    )


@task_app.command("list")
def task_list(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    status_filter: str | None = typer.Option(None, "--status", "-s", help="Filter by status."),
    limit: int = typer.Option(100, "--limit", min=1, max=1000),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List your tasks, optionally filtered by status."""
    base = _server_url(server_url)
    params: dict[str, Any] = {"limit": limit}
    if status_filter:
        params["status"] = status_filter
    with _client(base, headers=_headers(token)) as client:
        payload = _handle_response(client.get("/v1/tasks", params=params))
    if output_json:
        _print_json(payload)
        return
    tasks = payload if isinstance(payload, list) else payload.get("tasks", payload)
    table = _table("Tasks", ["Task ID", "Title", "Status", "Priority", "Created by"])
    for item in tasks or []:
        table.add_row(
            str(item.get("task_id", "")),
            str(item.get("title", "")),
            str(item.get("status", "")),
            str(item.get("priority", "")),
            str(item.get("created_by", "")),
        )
    console.print(table)
    console.print(f"[dim]{len(tasks or [])} task(s)[/dim]")


@task_app.command("get")
def task_get(
    task_id: str = typer.Argument(..., help="Task id."),
    wait: bool = typer.Option(
        False, "--wait", help="Poll until the task reaches a terminal state."
    ),
    wait_timeout: float = typer.Option(
        300.0, "--wait-timeout", min=1, help="Seconds to wait with --wait."
    ),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Fetch a task and its result; with --wait, poll until it finishes."""
    base = _server_url(server_url)
    headers = _headers(token)
    deadline = time.monotonic() + wait_timeout
    with _client(base, headers=headers) as client:
        payload = _handle_response(client.get(f"/v1/tasks/{task_id}"))
        if wait:
            while isinstance(payload, dict) and payload.get("status") in ("pending", "running"):
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.5)
                payload = _handle_response(client.get(f"/v1/tasks/{task_id}"))
    if output_json:
        _print_json(payload)
        return
    task = payload if isinstance(payload, dict) else {}
    table = _table(f"Task — {task_id}", ["Field", "Value"])
    for key in ("task_id", "title", "status", "priority", "created_by"):
        table.add_row(key, str(task.get(key, "-")))
    table.add_row("input", str(task.get("input", "-"))[:120])
    output = task.get("output") or {}
    if isinstance(output, dict) and output:
        table.add_row("result", str(output.get("summary", ""))[:2000])
        table.add_row("verification", str(output.get("verification", "-")))
    if task.get("error"):
        table.add_row("error", str(task.get("error")))
    console.print(table)


@task_app.command("status")
def task_status(
    task_id: str = typer.Argument(..., help="Task id."),
    status_value: str = typer.Argument(
        ..., help="New lifecycle state (e.g. pending, running, blocked, failed)."
    ),
    error: str | None = typer.Option(None, "--error", help="Optional error message."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token (overrides AGENCY_API_TOKEN)."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Transition a task into a new lifecycle state."""
    base = _server_url(server_url)
    with _client(base, headers=_headers(token)) as client:
        payload = _handle_response(
            client.patch(
                f"/v1/tasks/{task_id}/status",
                json={"status": status_value, "error": error},
            )
        )
    if output_json:
        _print_json(payload)
        return
    console.print(f"[green]Task[/green] [bold]{task_id}[/bold] -> [cyan]{status_value}[/cyan]")


# --------------------------------------------------------------------------- #
# Memory: agency memory search
# --------------------------------------------------------------------------- #


@memory_app.command("status")
def memory_status() -> None:
    """Check the configured local AMS database and its search index."""
    import sqlite3

    from agency.memory.maintenance import status as ams_status

    try:
        report = ams_status()
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(report, indent=2))
    if not report["ready"]:
        raise typer.Exit(1)


@memory_app.command("backfill-jina")
def memory_backfill_jina(batch_size: int = typer.Option(16, "--batch-size", min=1, max=32)) -> None:
    """Send active adapter notes missing Jina vectors to Jina and save the results."""
    import asyncio

    from dotenv import load_dotenv

    from agency.config.settings import resolve_env_file
    from agency.memory.maintenance import backfill_jina

    load_dotenv(resolve_env_file(), override=False, encoding="utf-8-sig")
    updated = asyncio.run(backfill_jina(batch_size=batch_size))
    typer.echo(json.dumps({"updated": updated}))


@memory_app.command("search")
def memory_search(
    query: str = typer.Argument(..., help="Free-text query."),
    local: bool = typer.Option(False, "--local", help="Search local AMS as the host operator."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    agent_id: str | None = typer.Option(None, "--agent-id", help="Scope to one agent."),
    limit: int = typer.Option(10, "--limit", "-n", min=1, max=100),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Search agent memory (full-text)."""
    if local:
        import asyncio
        import sqlite3

        from agency.memory.maintenance import search

        if not agent_id:
            raise typer.BadParameter("--local requires --agent-id")
        try:
            with redirect_stdout(sys.stderr):
                results = asyncio.run(search(agent_id, query, limit))
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise typer.BadParameter(str(exc)) from exc
        payload: Any = {"query": query, "results": results, "count": len(results)}
    else:
        base = _server_url(server_url)
        params: dict[str, Any] = {"q": query, "limit": limit}
        if agent_id:
            params["agent_id"] = agent_id
        with _client(base) as client:
            payload = _handle_response(client.get("/v1/memory/search", params=params))
    if output_json:
        _print_json(payload)
        return
    items = (
        payload if isinstance(payload, list) else payload.get("results", payload.get("items", []))
    )
    table = _table(f"Memory results for '{query}'", ["ID", "Agent", "Tier", "Content"])
    for item in items or []:
        content = str(item.get("content", ""))
        table.add_row(
            str(item.get("id", ""))[:12],
            str(item.get("agent_id", "")),
            str(item.get("tier", "")),
            content[:120],
        )
    console.print(table)
    console.print(f"[dim]{len(items or [])} result(s)[/dim]")


# --------------------------------------------------------------------------- #
# Evidence: agency evidence list
# --------------------------------------------------------------------------- #


@evidence_app.command("list")
def evidence_list(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    severity: str | None = typer.Option(None, "--severity", help="Filter by severity."),
    target: str | None = typer.Option(None, "--target", help="Substring match on target."),
    verification_status: str | None = typer.Option(None, "--verification-status"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List evidence findings with optional filters."""
    base = _server_url(server_url)
    params: dict[str, Any] = {"limit": limit}
    if severity:
        params["severity"] = severity
    if target:
        params["target"] = target
    if verification_status:
        params["verification_status"] = verification_status
    with _client(base) as client:
        payload = _handle_response(client.get("/v1/evidence", params=params))
    if output_json:
        _print_json(payload)
        return
    findings = payload if isinstance(payload, list) else payload.get("findings", [])
    table = _table("Findings", ["ID", "Target", "Severity", "Confidence", "Verification"])
    for item in findings or []:
        table.add_row(
            str(item.get("id", "")),
            str(item.get("target", "")),
            str(item.get("severity", "-")),
            str(item.get("confidence", "")),
            str(item.get("verification_status", "")),
        )
    console.print(table)
    console.print(f"[dim]{len(findings or [])} finding(s)[/dim]")


@evidence_app.command("get")
def evidence_get(
    finding_id: str = typer.Argument(..., help="Finding id."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Fetch one finding by id."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get(f"/v1/evidence/{finding_id}"))
    if output_json:
        _print_json(payload)
        return
    finding = payload if isinstance(payload, dict) else {}
    table = _table(f"Finding — {finding_id}", ["Field", "Value"])
    for key in ("id", "target", "severity", "confidence", "verification_status"):
        table.add_row(key, str(finding.get(key, "-")))
    console.print(table)


@evidence_app.command("trail")
def evidence_trail(
    finding_id: str = typer.Argument(..., help="Finding id."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Show the append-only evidence trail for a finding, oldest first."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get(f"/v1/evidence/{finding_id}/trail"))
    if output_json:
        _print_json(payload)
        return
    entries = payload if isinstance(payload, list) else []
    table = _table(f"Evidence trail — {finding_id}", ["Timestamp", "Actor", "Action", "Detail"])
    for item in entries:
        table.add_row(
            str(item.get("created_at", "-")),
            str(item.get("actor", "-")),
            str(item.get("action", "-")),
            str(item.get("detail", "-"))[:100],
        )
    console.print(table)
    console.print(f"[dim]{len(entries)} entr(y|ies)[/dim]")


# --------------------------------------------------------------------------- #
# Risk: agency risk report
# --------------------------------------------------------------------------- #


@risk_app.command("report")
def risk_report(
    finding_id: str = typer.Argument(..., help="Finding id to assess."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Show the risk vector and category for a finding."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get(f"/v1/risk/{finding_id}"))
    if output_json:
        _print_json(payload)
        return
    risk = payload.get("risk", payload) if isinstance(payload, dict) else {}
    category = payload.get("category", "?") if isinstance(payload, dict) else "?"
    table = _table(f"Risk report — {finding_id} [{category}]", ["Dimension", "Value"])
    for key in (
        "impact",
        "likelihood",
        "confidence",
        "exposure",
        "exploitability",
        "detectability",
        "reversibility",
        "blast_radius",
    ):
        table.add_row(key, str(risk.get(key, "-") if isinstance(risk, dict) else "-"))
    console.print(table)
    if isinstance(payload, dict) and payload.get("category"):
        console.print(f"[bold]Category:[/bold] {payload['category']}")


# --------------------------------------------------------------------------- #
# Bridges: agency bridge list / execute / health
# --------------------------------------------------------------------------- #


@bridge_app.command("list")
def bridge_list(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List registered bridges with capabilities and circuit state."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get("/v1/bridges"))
    if output_json:
        _print_json(payload)
        return
    bridges = payload if isinstance(payload, list) else []
    table = _table("Bridges", ["Name", "Circuit", "Capabilities"])
    for item in bridges:
        caps = item.get("capabilities", {})
        cap_summary = (
            ", ".join(f"{k}:{v}" for k, v in caps.items()) if isinstance(caps, dict) else str(caps)
        )
        table.add_row(
            str(item.get("name", "-")),
            str(item.get("circuit", "-")),
            cap_summary,
        )
    console.print(table)
    console.print(f"[dim]{len(bridges)} bridge(s)[/dim]")


@bridge_app.command("execute")
def bridge_execute(
    name: str = typer.Argument(..., help="Bridge name from `bridge list`."),
    task: str = typer.Argument(..., help="Natural-language instruction for the bridge."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Execute a task via the named bridge behind its circuit breaker."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.post(f"/v1/bridges/{name}/execute", json={"task": task}))
    if output_json:
        _print_json(payload)
        return
    console.print(
        f"[green]Bridge[/green] [bold]{name}[/bold] -> [cyan]{payload.get('status', '-')}[/cyan]"
    )
    output = str(payload.get("output", ""))
    if output:
        console.print(Panel(output, title="Output", expand=False))
    if payload.get("error"):
        console.print(f"[red]Error:[/red] {payload['error']}")


@bridge_app.command("health")
def bridge_health(
    name: str = typer.Argument(..., help="Bridge name from `bridge list`."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Liveness probe for a single bridge."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get(f"/v1/bridges/{name}/health"))
    if output_json:
        _print_json(payload)
        return
    healthy = bool(payload.get("healthy", False)) if isinstance(payload, dict) else False
    style = "green" if healthy else "red"
    console.print(f"Bridge [bold]{name}[/bold] healthy: [{style}]{healthy}[/{style}]")


# --------------------------------------------------------------------------- #
# Governance: agency governance proposals / vote
# --------------------------------------------------------------------------- #


@governance_app.command("proposals")
def governance_proposals(
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List all open governance proposals."""
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(client.get("/v1/governance/proposals"))
    if output_json:
        _print_json(payload)
        return
    proposals = payload.get("proposals", []) if isinstance(payload, dict) else []
    table = _table(
        "Governance Proposals", ["ID", "Type", "Proposer", "Status", "Quorum", "Votes", "Expires"]
    )
    for item in proposals:
        table.add_row(
            str(item.get("proposal_id", "-")),
            str(item.get("proposal_type", "-")),
            str(item.get("proposer_id", "-")),
            str(item.get("status", "-")),
            str(item.get("quorum_required", "-")),
            str(item.get("vote_count", "-")),
            str(item.get("expires_at", "-")),
        )
    console.print(table)
    console.print(f"[dim]{len(proposals)} proposal(s)[/dim]")


@governance_app.command("vote")
def governance_vote(
    proposal_id: str = typer.Argument(..., help="Proposal id."),
    decision: str = typer.Argument(..., help="approve, deny, or abstain."),
    evidence: Annotated[
        list[str] | None, typer.Option("--evidence", "-e", help="Evidence reference (repeatable).")
    ] = None,
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Cast the authenticated owner's vote on an open proposal."""
    if decision not in ("approve", "deny", "abstain"):
        _fail("decision must be 'approve', 'deny', or 'abstain'")
        return
    base = _server_url(server_url)
    with _client(base) as client:
        payload = _handle_response(
            client.post(
                "/v1/governance/vote",
                json={"proposal_id": proposal_id, "decision": decision, "evidence": evidence or []},
            )
        )
    if output_json:
        _print_json(payload)
        return
    console.print(
        f"[green]Vote cast[/green] on proposal [bold]{proposal_id}[/bold] -> [cyan]{decision}[/cyan]"
    )


# --------------------------------------------------------------------------- #
# Forge: governed coding-agent runs
# --------------------------------------------------------------------------- #
# Forge: governed coding-agent runs
# --------------------------------------------------------------------------- #


def _is_broad_unscoped_task(task: str) -> bool:
    words = task.strip().split()
    if len(words) <= 2 or len(words) > 16:
        return False
    lowered = task.casefold()
    # Any concrete file/module/symbol cue means the task is scoped to a codebase target.
    cues = (".py", ".ts", ".js", ".md", "/", "\\", "_", "agency", "butler", "forge", "pilot", "ide")
    if any(token in lowered for token in cues):
        return False
    broad_verbs = (
        "build",
        "create",
        "make",
        "write",
        "implement",
        "develop",
        "generate",
        "design",
    )
    return len(words) <= 8 or words[0].strip(".,:;!").casefold() in broad_verbs


@forge_app.command("code")
def forge_code(
    task: str = typer.Argument(..., help="Natural-language coding task."),
    repo: str = typer.Option("", "--repo", "-r", help="Repository root (must be a git repo)."),
    agent: str = typer.Option("opencode", "--agent", help="Coding agent: opencode."),
    model: str = typer.Option(
        "opencode/muse-ember-1.1-free", "--model", "-m", help="Model for opencode."
    ),
    run_tests: bool = typer.Option(False, "--run-tests", help="Run repository tests after edits."),
    test_path: str = typer.Option("", "--test-path", help="Test path(s) to run (comma-separated)."),
    cleanup: bool = typer.Option(False, "--cleanup", help="Remove the worktree after the run."),
    work_order: str = typer.Option(
        "", "--work-order", help="Path to a rendered striker work order; overrides <task>."
    ),
    expect_file: Annotated[
        list[str] | None,
        typer.Option(
            "--expect-file",
            help="Required deliverable path (repeatable); missing or out-of-scope changes fail the gate.",
        ),
    ] = None,
    allow_dirty_tree: bool = typer.Option(
        False,
        "--allow-dirty-tree",
        help="Dispatch even when the main checkout has uncommitted tracked changes.",
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit the full report as JSON."),
) -> None:
    """Run a coding agent in an isolated worktree, then Forge gates."""
    explicit_repo = bool(repo)
    if repo == "":
        repo = "."
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        _fail(f"repo not found: {repo_path}")
        return
    if agent != "opencode":
        _fail(f"unsupported agent: {agent}")
        return
    if work_order:
        order_path = Path(work_order)
        if not order_path.is_file():
            _fail(f"work order not found: {order_path}")
            return
        task = order_path.read_text(encoding="utf-8")
    elif not explicit_repo and not expect_file and not test_path and _is_broad_unscoped_task(task):
        _fail(
            "Broad task without --repo, --expect-file, or --work-order. "
            "Specify --repo PATH or bounded deliverables (--expect-file PATH)."
        )
        return
    # One supported command for every launch path (A03/A04/A05); the runner
    # boundary takes a list, the builder returns an immutable tuple.
    cmd = list(build_worker_command(model=model))
    test_paths = [p.strip() for p in test_path.split(",") if p.strip()] if test_path else []
    report = run_external_agent(
        repo_path,
        cmd,
        task,
        run_tests_flag=run_tests,
        test_paths=test_paths or None,
        cleanup=cleanup,
        expected_files=expect_file or None,
        allow_dirty_tree=allow_dirty_tree,
    )
    if output_json:
        _print_json(report.model_dump(mode="json"))
        return
    style = "green" if report.gate == "PASS" else "red"
    console.print(f"Forge gate: [{style}]{report.gate}[/{style}]")
    console.print(f"Worktree: {report.worktree_path}")
    console.print(f"Changed: {', '.join(report.changed_paths) or '(none)'}")
    console.print(f"Inspection: {report.inspection.gate}")
    console.print(f"Security: {report.security.gate}")
    if report.tests is not None:
        console.print(f"Tests: {report.tests.gate}")
    if report.gate != "PASS":
        raise typer.Exit(1)


@forge_app.command("self-improve")
def forge_self_improve(
    reports: Path = typer.Option(  # noqa: B008
        ..., "--reports", help="JSON file holding a list of Forge report objects."
    ),
    repo: str = typer.Option(..., "--repo", help="owner/repo to file issues against."),
    repo_path: Path = typer.Option(  # noqa: B008
        ..., "--repo-path", help="Absolute local repository directory for queued jobs."
    ),
    approved_by: str = typer.Option(
        "", "--approved-by", help="Named human approver (required to publish)."
    ),
    execute: bool = typer.Option(
        False, "--execute", help="Publish issues; without it every run is a dry run."
    ),
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
    proof_log: Path | None = typer.Option(  # noqa: B008
        None, "--proof-log", help="Append-only publication proof."
    ),
    limit: int = typer.Option(10, "--limit", min=1, max=100, help="Max problems to process."),
    output_json: bool = typer.Option(False, "--json", help="Emit proof/caveats as JSON."),
) -> None:
    """Detect failed Forge gates, draft issues and queue jobs (never dispatch)."""
    from agency.forge.orchestration import BlacksmithOps, make_blacksmith_ops
    from agency.forge.self_improve import (
        bridge_issue_to_job,
        detect_problems,
        plan_issue,
        publish_issue,
    )

    try:
        raw = json.loads(reports.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _fail(f"cannot read --reports JSON: {exc}")
        return
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        _fail("--reports must contain a JSON list of report objects")
        return
    local_repo = repo_path.resolve()
    if not local_repo.is_dir():
        _fail(f"repo not found: {local_repo}")
        return

    dry_run = not execute
    candidates = detect_problems(raw)[:limit]
    proof: list[dict[str, Any]] = []
    caveats: set[str] = {"job_queued_never_dispatched" if execute else "no_job_queued_dry_run"}
    ops: BlacksmithOps | None = None
    with redirect_stdout(sys.stderr) if output_json else nullcontext():
        try:
            for candidate in candidates:
                draft = plan_issue(candidate, repo=repo)
                published = publish_issue(
                    draft,
                    approved_by=approved_by,
                    dry_run=dry_run,
                    proof_log=str(proof_log) if proof_log else None,
                )
                caveats.update(published.caveats)
                job_id = ""
                job_state = ""
                if published.published:
                    if ops is None:
                        ops = make_blacksmith_ops(db)
                    try:
                        job = bridge_issue_to_job(
                            ops,
                            issue_url=published.issue_url,
                            repo_path=str(local_repo),
                            task_id=candidate.task_id,
                            title=candidate.title,
                        )
                    except ValueError as exc:
                        _fail(f"cannot queue job: {exc}")
                        return
                    job_id = job.job_id
                    job_state = job.state.value
                proof.append(
                    {
                        "key": published.key,
                        "task_id": candidate.task_id,
                        "title": candidate.title,
                        "gate": published.gate,
                        "published": published.published,
                        "issue_url": published.issue_url,
                        "approved_by": published.approved_by,
                        "blocked_reasons": list(published.blocked_reasons),
                        "commands": list(draft.commands),
                        "job_id": job_id,
                        "job_state": job_state,
                    }
                )
        finally:
            if ops is not None:
                ops.close()

    result: dict[str, Any] = {
        "dry_run": dry_run,
        "approved_by": approved_by.strip(),
        "repo": repo,
        "problem_count": len(candidates),
        "proof": proof,
        "caveats": sorted(caveats),
    }
    if output_json:
        _print_json(result)
        return
    console.print(f"Forge self-improve: {len(candidates)} problem(s) (dry_run={dry_run})")
    for item in proof:
        console.print(
            f"  {item['gate']} {item['key']} published={item['published']} job={item['job_id'] or '-'}"
        )
        if item["blocked_reasons"]:
            console.print(f"    blocked: {', '.join(item['blocked_reasons'])}")
    console.print("Caveats: " + ", ".join(result["caveats"]))


@forge_app.command("mcp")
def forge_mcp(
    transport: str = typer.Option("stdio", "--transport", "-t", help="stdio or http."),
    host: str = typer.Option("127.0.0.1", "--host", help="HTTP bind host (loopback only)."),
    port: int = typer.Option(8765, "--port", "-p", help="HTTP bind port."),
    token_file: str = typer.Option("", "--token-file", help="File holding the bearer token."),
    max_concurrent: int = typer.Option(
        0, "--max-concurrent", help="Concurrent MCP calls (0 = env/default, max 64)."
    ),
    queue_timeout: float = typer.Option(
        -1.0, "--queue-timeout", help="Seconds to wait for a slot (-1 = env/default)."
    ),
) -> None:
    """Serve the Forge over MCP so external agents can drive governed builds.

    stdio needs no token (the caller already owns this process). HTTP requires
    AGENCY_MCP_TOKEN or --token-file; with neither the command exits instead of
    serving unauthenticated.
    """
    from agency.forge.mcp_server import McpConfig, create_http_app, serve_stdio

    if transport not in ("stdio", "http"):
        _fail("transport must be 'stdio' or 'http'")
        return
    token = ""
    if token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            _fail(f"cannot read token file: {exc}")
            return
    elif os.environ.get("AGENCY_MCP_TOKEN"):
        token = os.environ["AGENCY_MCP_TOKEN"]
    config = McpConfig(token=token)
    if max_concurrent > 0:
        config = config.model_copy(update={"max_concurrent_calls": max(1, min(64, max_concurrent))})
    if queue_timeout >= 0:
        config = config.model_copy(update={"queue_timeout_s": max(0.0, min(300.0, queue_timeout))})
    if transport == "http":
        if host not in ("127.0.0.1", "localhost", "::1"):
            _fail("HTTP transport binds loopback only")
            return
        if not token:
            _fail("HTTP transport requires AGENCY_MCP_TOKEN or --token-file")
            return
        console.print(f"[green]Forge MCP listening[/green] on http://{host}:{port}/mcp")
        import uvicorn

        uvicorn.run(create_http_app(config), host=host, port=port, log_level="warning")
        return
    raise typer.Exit(serve_stdio(config))


@forge_app.command("status")
def forge_status(
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
    output_json: bool = typer.Option(False, "--json", help="Emit the status as JSON."),
) -> None:
    """Show the Blacksmith's Forge job queue (read-only; no ship authority)."""
    from agency.forge.orchestration import BlacksmithOps

    ops = BlacksmithOps(db)
    try:
        status = ops.status()
    finally:
        ops.close()
    if output_json:
        _print_json(status.model_dump(mode="json"))
        return
    console.print(f"Forge jobs: {status.total}")
    for state, count in sorted(status.by_state.items()):
        console.print(f"  {state}: {count}")
    if status.blocked:
        console.print("Blocked (escalate to human): " + ", ".join(status.blocked))
    for job in status.recent:
        console.print(f"  {job.job_id[:8]} {job.state.value} {job.title} gate={job.gate or '-'}")


@forge_app.command("approvals")
def forge_approvals(
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
    output_json: bool = typer.Option(False, "--json", help="Emit the briefs as JSON."),
) -> None:
    """List Forge jobs waiting for a human decision (read-only)."""
    from agency.forge.approvals import list_briefs
    from agency.forge.orchestration import BlacksmithOps

    ops = BlacksmithOps(db)
    try:
        briefs = list_briefs(ops)
    finally:
        ops.close()
    if output_json:
        _print_json([brief.model_dump(mode="json") for brief in briefs])
        return
    if not briefs:
        console.print("No jobs are awaiting a human decision.")
    for brief in briefs:
        console.print(
            f"  {brief.job_id} {brief.title} gate={brief.gate or '-'} "
            f"report={brief.report_id or '-'}"
        )


@forge_app.command("approve")
def forge_approve(
    job_id: str = typer.Argument(..., help="Job id awaiting a human decision."),
    approver: str = typer.Option(..., "--approver", help="Named human approver."),
    decision: str = typer.Option("approve", "--decision", help="approve or reject."),
    note: str = typer.Option("", "--note", help="Bounded decision note."),
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
) -> None:
    """Record a human decision. Never merges, releases or deploys."""
    from agency.forge.approvals import ApprovalError, decide
    from agency.forge.orchestration import BlacksmithOps

    ops = BlacksmithOps(db)
    try:
        record = decide(ops, job_id, approver, decision, note=note)
    except ApprovalError as exc:
        _fail(str(exc))
        return
    finally:
        ops.close()
    console.print(
        f"Recorded {record.decision} by {record.approver} for {record.job_id} "
        f"(state={record.state_after}). No merge or release was performed."
    )


@forge_app.command("submit")
def forge_submit(
    title: str = typer.Option(..., "--title", help="Short job title."),
    task: str = typer.Option(..., "--task", help="Work order task text."),
    repo: str = typer.Option(..., "--repo", help="Absolute repo path."),
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
    role: str = typer.Option("", "--role", help="Worker role; defaults to the route role."),
    job_class: str = typer.Option("auto", "--class", help="auto, trivial, standard or risky."),
    acceptance: str = typer.Option("", "--acceptance", help="Comma-separated acceptance items."),
    test_paths: str = typer.Option("", "--test-paths", help="Comma-separated test paths."),
    verify_command: str = typer.Option(
        "", "--verify-command", help="Runtime start command for risky jobs."
    ),
    verify_endpoint: list[str] = typer.Option(  # noqa: B008
        (), "--verify-endpoint", help="URL to poll for risky jobs; repeat for more."
    ),
    critic: list[str] = typer.Option(  # noqa: B008
        (),
        "--critic",
        help="Risky-job critic verdict (APPROVE/REJECT/UNCERTAIN); repeat for two families.",
    ),
    critic_family: list[str] = typer.Option(  # noqa: B008
        (),
        "--critic-family",
        help="Named live critic preset; repeat with a second distinct family for risky jobs.",
    ),
    feature: str = typer.Option(
        "", "--feature", help="Feature name whose spec gate must pass before dispatch."
    ),
    holdout: list[str] = typer.Option(  # noqa: B008
        (), "--holdout", help="JSON holdout scenario object; repeat for more."
    ),
    gold_file: str = typer.Option(
        "", "--gold-file", help="Human-owned gold set JSON for risky jobs."
    ),
    results_file: str = typer.Option("", "--results-file", help="Gold-set prompt/output JSON."),
    apprentice_scaffold: bool = typer.Option(
        False, "--apprentice-scaffold", help="Submit an internal Apprentice scaffold job."
    ),
    scope: str = typer.Option("", "--scope", help="docs or code; omit to derive from the work."),
    contract_sha256: str = typer.Option("", "--contract-sha256", help="Approved contract digest."),
    acceptance_ids: str = typer.Option(
        "", "--acceptance-ids", help="Comma-separated acceptance ids."
    ),
    language: str = typer.Option("", "--language", help="Worker language hint."),
) -> None:
    """Submit one bounded job to the Blacksmith queue (QUEUED, not dispatched)."""
    from agency.forge.orchestration import derive_intake_scope, make_blacksmith_ops
    from agency.forge.routing import resolve_route, route_job

    # Validate before routing: the old code fed "trivial"/"risky" through the
    # free-text classifier, which collapsed both to "standard".
    key = str(job_class or "").strip().lower()
    if key not in ("auto", "trivial", "standard", "risky"):
        raise typer.BadParameter("--class must be auto, trivial, standard or risky")
    explicit_scope = str(scope or "").strip()
    if explicit_scope and explicit_scope not in ("docs", "code"):
        raise typer.BadParameter("--scope must be docs or code")
    parsed_test_paths = tuple(x.strip() for x in test_paths.split(",") if x.strip())
    parsed_acceptance_ids = tuple(x.strip() for x in acceptance_ids.split(",") if x.strip())
    effective_scope = explicit_scope or derive_intake_scope(
        title,
        task,
        test_paths=parsed_test_paths,
        acceptance_ids=parsed_acceptance_ids,
        contract_sha256=contract_sha256,
        job_class=key if key in ("trivial", "risky") else "",
    )
    if apprentice_scaffold:
        if key in ("standard", "risky"):
            raise typer.BadParameter("--apprentice-scaffold requires --class trivial (or auto)")
        if role and str(role).strip().lower() != "apprentice":
            raise typer.BadParameter("--apprentice-scaffold requires --role apprentice")
        if effective_scope != "code" or not parsed_test_paths:
            raise typer.BadParameter("--apprentice-scaffold requires --scope code and --test-paths")
        chosen = resolve_route("trivial", task)
        effective_role = "apprentice"
        effective_model = ""
    else:
        chosen = route_job(title, task) if key == "auto" else resolve_route(key, task)
        effective_role = role or chosen.role
        effective_model = chosen.model
    ops = make_blacksmith_ops(db)
    try:
        job = ops.submit(
            title,
            task,
            repo,
            acceptance=tuple(x.strip() for x in acceptance.split(",") if x.strip()),
            test_paths=parsed_test_paths,
            scope=effective_scope,
            contract_sha256=contract_sha256,
            acceptance_ids=parsed_acceptance_ids,
            language=language,
            apprentice_scaffold=apprentice_scaffold,
            role=effective_role,
            route=chosen.job_class,
            model=effective_model,
            tool_budget=chosen.tool_budget,
            verify_command=verify_command,
            verify_endpoints=tuple(verify_endpoint),
            risky_critics=tuple(critic),
            critic_families=tuple(critic_family),
            feature=feature,
            holdout_scenarios=tuple(json.loads(item) for item in holdout),
            risky_gold_file=gold_file,
            risky_results_file=results_file,
        )
    finally:
        ops.close()
    console.print(f"Submitted {job.job_id} ({job.role}) -> {job.state.value}")


@forge_app.command("dispatch")
def forge_dispatch(
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
    command: str = typer.Option(
        "",
        "--command",
        help="Striker command; {workdir} and {task} are substituted. Optional for internal jobs.",
    ),
    worktree_root: str = typer.Option("", "--worktree-root", help="Optional worktree root."),
    env_file: str = typer.Option("", "--env-file", help="Optional .env to load before review."),
) -> None:
    """Dispatch one queued job through the Blacksmith. No auto-merge or release."""
    from agency.forge.env_config import load_env_file
    from agency.forge.orchestration import make_blacksmith_ops

    if env_file:
        loaded = load_env_file(env_file)
        console.print(f"Loaded {len(loaded)} env keys (values hidden).")

    ops = make_blacksmith_ops(
        db,
        command=tuple(shlex.split(command)) if command and command.strip() else None,
        worktree_root=worktree_root or None,
    )
    try:
        job = ops.dispatch_next()
    finally:
        ops.close()
    if job is None:
        console.print("No queued job to dispatch.")
        return
    console.print(f"Job {job.job_id}: {job.state.value} gate={job.gate or '-'}")
    if job.failure_detail:
        console.print(job.failure_detail[:400])


@forge_app.command("run")
def forge_run(
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
    command: str = typer.Option(
        "",
        "--command",
        help="Worker command; {workdir}, {task}, {model} are substituted. Optional for internal jobs.",
    ),
    worktree_root: str = typer.Option("", "--worktree-root", help="Optional worktree root."),
    env_file: str = typer.Option("", "--env-file", help="Optional .env to load before review."),
    limit: int = typer.Option(2, "--limit", min=1, max=16, help="Workers to run at once."),
    max_jobs: int = typer.Option(10, "--max-jobs", min=1, help="Stop after this many dispatches."),
    heartbeat_interval: float = typer.Option(
        1.0,
        "--heartbeat-interval",
        min=0.0,
        max=30.0,
        help="Seconds between lease refreshes while a worker runs (0 disables).",
    ),
) -> None:
    """Run a bounded number of Blacksmith dispatchers in parallel."""
    from agency.forge.concurrency import run_queue
    from agency.forge.env_config import load_env_file
    from agency.forge.load_harness import (
        Admission,
        cap_concurrency,
        format_load_report,
        run_load_probe,
    )
    from agency.forge.orchestration import BlacksmithOps, JobState, make_blacksmith_ops

    if env_file:
        console.print(f"Loaded {len(load_env_file(env_file))} env keys (values hidden).")

    def factory() -> BlacksmithOps:
        return make_blacksmith_ops(
            db,
            command=tuple(shlex.split(command)) if command and command.strip() else None,
            worktree_root=worktree_root or None,
            heartbeat_interval_s=heartbeat_interval,
        )

    # Snapshot the dispatchable depth (read-only; no job is claimed) and offer
    # one synthetic job per configured worker slot to the load harness. When
    # it advises backpressure, cap concurrency instead of starting more
    # workers than the queue can absorb.
    probe_ops = factory()
    try:
        by_state = probe_ops.status().by_state
    finally:
        probe_ops.close()
    remaining = by_state.get(JobState.QUEUED.value, 0) + by_state.get(JobState.FAILED.value, 0)

    def admit(_job: object) -> Admission:
        nonlocal remaining
        if remaining <= 0:
            return Admission(accepted=False)
        remaining -= 1
        return Admission(accepted=True)

    report = run_load_probe(admit, max_jobs=limit)
    effective_limit = cap_concurrency(limit, report)
    if effective_limit != limit:
        console.print(format_load_report(report))
        console.print(
            f"backpressure {report.backpressure.value}: "
            f"concurrency capped {limit} -> {effective_limit}"
        )

    jobs = run_queue(factory, limit=effective_limit, max_jobs=max_jobs)
    if not jobs:
        console.print("No queued jobs to run.")
        return
    for job in jobs:
        console.print(f"{job.job_id}: {job.state.value} gate={job.gate or '-'}")


@forge_app.command("pipeline")
def forge_pipeline_cmd(
    root: str = typer.Option(".", "--root", help="Repository root to check."),
    changed_path: list[str] = typer.Option(  # noqa: B008
        (), "--changed-path", help="Changed path to check; repeat for more."
    ),
    run_tests: bool = typer.Option(
        False,
        "--run-tests/--no-run-tests",
        help="Run the repository tests (default: diagnostic run without tests).",
    ),
    test_path: list[str] = typer.Option(  # noqa: B008
        (), "--test-path", help="Test path to run; repeat for more."
    ),
    run_review: bool = typer.Option(
        False, "--run-review/--no-run-review", help="Run the LLM review check."
    ),
    output_json: bool = typer.Option(False, "--json", help="Emit the verdict as JSON."),
) -> None:
    """Run the Forge pipeline and list every check, explicit missing evidence included."""
    from agency.forge.pipeline import run_pipeline

    root_path = Path(root).resolve()
    if not root_path.is_dir():
        _fail(f"root not found: {root_path}")
    paths = [p.strip() for p in changed_path if p.strip()]
    if not paths:
        _fail("no changed paths: pass --changed-path (repeat for more)")
    with redirect_stdout(sys.stderr) if output_json else nullcontext():
        report = run_pipeline(
            root_path,
            paths,
            run_tests_flag=run_tests,
            test_paths=[p.strip() for p in test_path if p.strip()] or None,
            run_review_flag=run_review,
        )
    if output_json:
        _print_json(
            {
                "report_id": report.report_id,
                "gate": report.gate,
                "checks": report.checks,
                "missing_evidence": list(report.missing_evidence),
                "caveats": list(report.caveats),
                "note": report.note,
            }
        )
    else:
        style = "green" if report.gate == "PASS" else "red"
        console.print(f"Forge pipeline gate: [{style}]{report.gate}[/{style}]")
        console.print(
            "checks: " + ", ".join(f"{name}={state}" for name, state in report.checks.items())
        )
        missing = ", ".join(f"{name} ({report.checks[name]})" for name in report.missing_evidence)
        console.print(f"missing evidence: {missing or 'none'}")
        console.print(f"caveats: {', '.join(report.caveats) or 'none'}")
        console.print(f"report: {report.report_id}")
    if report.gate != "PASS":
        raise typer.Exit(code=1)


@forge_app.command("jobs")
def forge_jobs_cmd(
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
    watch: bool = typer.Option(False, "--watch", help="Keep polling until interrupted."),
    interval: float = typer.Option(2.0, "--interval", min=0.5, help="Seconds between polls."),
    ticks: int = typer.Option(5, "--ticks", min=1, help="Polls when --watch is set."),
    view: bool = typer.Option(False, "--view", help="Render the read-only live job view."),
) -> None:
    """List queued/recent jobs, or watch their state change."""
    import time

    from agency.forge.orchestration import (
        BlacksmithOps,
        heartbeat_age_s,
        lease_state,
    )

    for tick in range(ticks if watch else 1):
        ops = BlacksmithOps(db)
        try:
            recent = ops.status().recent
        finally:
            ops.close()
        if view:
            from agency.forge.live_view import render_jobs_view

            console.print(render_jobs_view(recent))
            continue
        console.print(f"-- poll {tick + 1}: {len(recent)} job(s) --")
        for job in recent:
            state = lease_state(job)
            if state != "IDLE":
                age = heartbeat_age_s(job.heartbeat_at)
                state = f"{state}:{age:.0f}s" if age is not None else state
            else:
                state = "-"
            console.print(
                f"{job.job_id[:8]} {job.state.value:16} {job.gate or '-':8} "
                f"hb={state:14} {job.title[:52]}"
            )
        if watch and tick + 1 < ticks:
            time.sleep(interval)


@forge_app.command("verify")
def forge_verify_cmd(
    root: str = typer.Option(..., "--root", help="Product root to serve."),
    command: str = typer.Option(..., "--command", help="Command that starts the product."),
    endpoint: list[str] = typer.Option(  # noqa: B008
        ..., "--endpoint", help="URL to poll; repeat for more."
    ),
    timeout: int = typer.Option(30, "--timeout", min=1, help="Seconds to wait."),
) -> None:
    """Start a product and poll real endpoints before signing evidence."""
    from agency.forge.runtime_verify import verify_runtime

    report = verify_runtime(root, shlex.split(command), list(endpoint), timeout_s=timeout)
    console.print(f"runtime gate: {report.gate}")
    for url, status in report.statuses:
        console.print(f"  {status} {url}")
    if report.note:
        console.print(report.note)


@forge_app.command("integrate")
def forge_integrate_cmd(
    repo: str = typer.Option(..., "--repo", help="Repository holding the parallel branches."),
    branch: list[str] = typer.Option(  # noqa: B008
        ..., "--branch", help="Branch to integrate; repeat for more."
    ),
    worktree: str = typer.Option(..., "--worktree", help="Empty worktree to combine changes in."),
    output_branch: str = typer.Option(
        "parallel/integration", "--output-branch", help="Base/integration branch."
    ),
    test: str = typer.Option("", "--test", help="Product test command (shell-quoted string)."),
    test_timeout: int = typer.Option(
        120, "--test-timeout", min=1, max=300, help="Bounded seconds for the test command."
    ),
) -> None:
    """Combine disjoint branches, run a test gate, and never merge or push."""
    from agency.forge.integration import propose_integration

    report = propose_integration(
        repo,
        list(branch),
        worktree=worktree,
        output_branch=output_branch,
        test_command=test,
        test_timeout_s=test_timeout,
    )
    console.print(f"integration gate: {report.gate}")
    console.print(f"test gate: {report.test_gate}")
    console.print(f"ready: {'yes' if report.ready else 'no'}")
    if report.test_timed_out:
        console.print(f"test command timed out after {test_timeout}s")
    if report.overlapping:
        console.print(f"overlaps: {', '.join(report.overlapping)}")
    if report.combined:
        console.print(f"combined: {', '.join(report.combined)}")
    console.print(report.note)


@forge_app.command("learn")
def forge_learn(
    input_path: str = typer.Option(..., "--input", help="JSON or text file of CI gate failures."),
    approver: str = typer.Option(
        "", "--approver", help="Named human approver; empty means capture only."
    ),
    role: str = typer.Option("striker", "--role", help="Role for candidate jobs."),
    seen_keys: str = typer.Option(
        "", "--seen-keys", help="Comma-separated idempotency keys from a prior run."
    ),
    store_path: str = typer.Option(
        "", "--store", help="JSONL key store; makes replay dedupe across processes."
    ),
    issue_repo: str = typer.Option(
        "", "--issue-repo", help="owner/name used for dry-run issue drafts."
    ),
) -> None:
    """Capture CI failures as deduped candidate jobs; never dispatch or merge."""
    from pathlib import Path

    from agency.forge.ci_feedback import ingest_ci_failures
    from agency.forge.correlation import CorrelationStore
    from agency.forge.improvement_bridge import bridge_failures

    store = CorrelationStore(store_path) if store_path else None
    prior_keys = (
        store.seen_keys()
        if store is not None
        else tuple(k.strip() for k in seen_keys.split(",") if k.strip())
    )
    payload = Path(input_path).read_text(encoding="utf-8", errors="replace")
    report = ingest_ci_failures(
        payload,
        role=role,
        seen_keys=prior_keys,
    )
    console.print(
        f"CI feedback: received={report.received} failures={report.failures} "
        f"duplicates={report.duplicates} candidates={len(report.candidates)}"
    )
    bridge = bridge_failures(
        report.candidates,
        approved_by=approver,
        seen_keys=prior_keys,
    )
    console.print(
        f"bridge: {bridge.gate} approved={bridge.approved} "
        f"proposals={len(bridge.proposals)} duplicates={bridge.duplicates}"
    )
    for proposal in bridge.proposals:
        console.print(
            f"PROPOSAL {proposal.candidate_key} {proposal.title} by {proposal.approved_by}"
        )
    for candidate in report.candidates[:5]:
        console.print(f"CANDIDATE {candidate.key} {candidate.title} (capture only)")
    if store is not None and issue_repo and approver:
        from agency.forge.maintenance_bridge import adapt_proposals

        try:
            drafts = adapt_proposals(bridge, report.candidates, repo=issue_repo, approver=approver)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        for draft in drafts:
            console.print(f"ISSUE_DRAFT {draft.key} {draft.title} (dry-run)")
            store.remember(draft.key)
            store.append(
                task_id=draft.key,
                transition="issue_draft",
                source_sha=draft.key,
                payload={"title": draft.title},
            )
    console.print("keys: " + ",".join(bridge.keys))


@forge_app.command("slo")
def forge_slo(
    metrics: Annotated[Path, typer.Option("--metrics", help="JSON metrics file.")],
    cost_cap: Annotated[
        float | None, typer.Option("--cost-cap", help="USD cap; unmetered fails closed.")
    ] = None,
    max_regressions: Annotated[int, typer.Option("--max-regressions", min=0)] = 2,
    max_blocked: Annotated[int, typer.Option("--max-blocked", min=0)] = 3,
) -> None:
    """Evaluate SLO halt rules from a metrics file. Never stops a worker itself."""
    from agency.forge.slo_halts import SLOPolicy, evaluate_slo_halts

    try:
        observed = json.loads(metrics.read_text(encoding="utf-8"))
        policy = SLOPolicy(
            max_first_pass_regressions=max_regressions,
            max_unresolved_blocked=max_blocked,
            cost_cap_usd=cost_cap,
        )
        decision = evaluate_slo_halts(observed, policy=policy)
    except (OSError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"slo: halt={decision.halt} reasons={','.join(decision.reasons) or 'none'} "
        f"cost_reported={decision.cost_reported}"
    )
    for caveat in decision.caveats:
        console.print(f"caveat: {caveat}")


@forge_app.command("trigger")
def forge_trigger(
    bundle: Annotated[Path, typer.Option("--bundle", help="Generated schedule bundle file.")],
    owner: Annotated[str, typer.Option("--owner", help="Named human owner.")],
    kill_switch: Annotated[
        str, typer.Option("--kill-switch", help="Path whose presence blocks all dispatch.")
    ] = "",
    active_jobs: Annotated[int, typer.Option("--active-jobs", help="Currently active jobs.")] = 0,
    max_concurrency: Annotated[int, typer.Option("--max-concurrency", help="Concurrency cap.")] = 4,
) -> None:
    """Evaluate one schedule occurrence. Never installs a scheduler or dispatches."""
    from agency.forge.trigger_runner import evaluate_trigger

    try:
        text = Path(bundle).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    decision = evaluate_trigger(
        text,
        owner=owner,
        kill_switch=Path(kill_switch) if kill_switch else None,
        active_jobs=active_jobs,
        max_concurrency=max_concurrency,
    )
    console.print(
        f"trigger: {decision.action} | {decision.reason} | "
        f"key={decision.key} | owner={decision.owner}"
    )
    console.print("decision-only: no scheduler installed, no job dispatched")


@forge_app.command("maintenance")
def forge_maintenance(
    kind: str = typer.Option(..., "--kind", help="Maintenance candidate kind."),
    signals: str = typer.Option("", "--signals", help="JSON file of observed signals."),
    repo: str = typer.Option(".", "--repo", help="Repository root to inspect."),
    dry_run: bool = typer.Option(True, "--dry-run/--execute", help="Dry-run by default."),
    approver: str = typer.Option("", "--approver", help="Named human approver."),
) -> None:
    """Produce maintenance candidates only; never queue, edit or dispatch."""
    from agency.forge.maintenance import plan_maintenance

    observed = json.loads(Path(signals).read_text(encoding="utf-8")) if signals else {}
    try:
        report = plan_maintenance(
            Path(repo).resolve(),
            kind,
            dry_run=dry_run,
            approver=approver,
            signals=observed,
        )
    except (OSError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    for candidate in report.candidates:
        console.print(
            f"CANDIDATE {candidate.key} {candidate.kind} {candidate.title} "
            f"| evidence: {candidate.evidence_ref}"
        )
    for caveat in report.caveats:
        console.print(f"caveat: {caveat}")
    console.print(
        f"maintenance: {report.kind} candidates={len(report.candidates)} dry_run={report.dry_run}"
    )


@forge_app.command("critic")
def forge_critic_cmd(
    task_id: str = typer.Option(..., "--task-id", help="Bounded task identifier."),
    diff_file: str = typer.Option(..., "--diff-file", help="Diff text to review."),
    verdict_a: str = typer.Option("APPROVE", "--verdict-a", help="First critic verdict."),
    verdict_b: str = typer.Option("REJECT", "--verdict-b", help="Second critic verdict."),
    family_a: str = typer.Option("family-a", "--family-a", help="First model family."),
    family_b: str = typer.Option("family-b", "--family-b", help="Second model family."),
    author: str = typer.Option("", "--author", help="Optional author id; empty means independent."),
    gold_file: str = typer.Option("", "--gold-file", help="Optional human-owned gold set JSON."),
    results_file: str = typer.Option("", "--results-file", help="Optional prompt->output JSON."),
) -> None:
    """Run a bounded two-family critic quorum and optional gold-set grading."""
    import json
    from pathlib import Path

    from agency.forge.gold_set import GoldSet, evaluate_gold_set
    from agency.forge.quorum import run_quorum

    diff = Path(diff_file).read_text(encoding="utf-8", errors="replace")
    critics = [
        {"critic_id": "critic-a", "model_family": family_a, "verdict": verdict_a},
        {"critic_id": "critic-b", "model_family": family_b, "verdict": verdict_b},
    ]
    quorum = run_quorum(task_id, diff, critics, author_id=author)
    console.print(f"quorum: {quorum.outcome}")
    for result in quorum.results:
        console.print(f"  {result.critic_id} {result.model_family}: {result.verdict}")

    if gold_file:
        payload = json.loads(Path(gold_file).read_text(encoding="utf-8"))
        owner = str(payload.get("owner", ""))
        gold = GoldSet(
            set_id=str(payload.get("set_id", "gold")),
            owner=owner,
            tasks=payload.get("tasks", []),
            version=int(payload.get("version", 1)),
        )
        observed = (
            json.loads(Path(results_file).read_text(encoding="utf-8")) if results_file else {}
        )
        report = evaluate_gold_set(gold, observed)
        console.print(f"gold set: {report.gate}")


@forge_app.command("escalate")
def forge_escalate_cmd(
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
    sla_seconds: int = typer.Option(86400, "--sla", min=1, help="Wait budget before escalation."),
) -> None:
    """Suggest escalations for stalled human decisions; never approves a job."""
    from agency.forge.escalation import EscalationPolicy, evaluate_escalation
    from agency.forge.orchestration import BlacksmithOps

    ops = BlacksmithOps(db)
    try:
        policy = EscalationPolicy(sla_seconds=sla_seconds)
        suggestions = [
            assessment
            for job in ops.status().recent
            if (assessment := evaluate_escalation(job, policy)).should_escalate
        ]
    finally:
        ops.close()
    if not suggestions:
        console.print("No escalations suggested.")
        return
    for item in suggestions:
        console.print(f"{item.job_id[:8]} {item.state} age={item.age_seconds}s: {item.suggestion}")


@forge_app.command("health")
def forge_health_cmd(
    db: str = typer.Option("forge_jobs.db", "--db", help="Job database path."),
) -> None:
    """Report loop health and an honest halt recommendation."""
    from agency.forge.loop_metrics import compute_loop_health

    health = compute_loop_health(db)
    console.print(health.render())


@forge_app.command("spec")
def forge_spec_cmd(
    feature: Annotated[str, typer.Option("--feature", help="Feature name under specs/.")],
    repo: Annotated[Path, typer.Option("--repo", help="Repository root; defaults to cwd.")] = Path(
        "."
    ),
) -> None:
    """Check that a feature has a complete, held-out-tested spec."""
    from agency.forge.spec_gate import check_spec_gate

    try:
        bundle = check_spec_gate(repo.resolve(), feature)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"feature: {bundle.feature} | complete: {bundle.complete}")
    for name, ok in bundle.required_files.items():
        console.print(f"  {'ok' if ok else 'MISSING'}: {name}")
    for path in bundle.heldout_paths:
        console.print(f"  holdout: {path}")
    for reason in bundle.reasons:
        console.print(f"  reason: {reason}")
    if not bundle.complete:
        raise typer.Exit(code=1)


@forge_app.command("plan")
def forge_plan_cmd(
    feature: Annotated[str, typer.Option("--feature", help="Feature name under specs/.")],
    repo: Annotated[Path, typer.Option("--repo", help="Repository root; defaults to cwd.")] = Path(
        "."
    ),
) -> None:
    """Print the ordered task waves for a feature spec (read-only)."""
    from agency.forge.spec_plan import read_task_waves

    try:
        bundle = read_task_waves(repo.resolve(), feature)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"feature: {bundle.feature} | source: {bundle.source}")
    for wave in bundle.waves:
        console.print(f"Wave {wave.index}: {wave.title}")
        for task in wave.tasks:
            console.print(f"  - {task}")
    for caveat in bundle.caveats:
        console.print(f"caveat: {caveat}")


@forge_app.command("deploy")
def forge_deploy(
    release: str = typer.Option(..., "--release", help="Release identifier."),
    target: str = typer.Option(..., "--target", help="Target environment."),
    step: str = typer.Option("staging", "--step", help="staging, smoke, canary or prod."),
    dry_run: bool = typer.Option(True, "--dry-run/--execute", help="Dry-run by default."),
    approver: str = typer.Option("", "--approver", help="Named human approver for prod."),
    rollback_file: str = typer.Option(
        "", "--rollback-file", help="JSON rollback plan required before prod."
    ),
    evidence: list[str] = typer.Option(  # noqa: B008
        (), "--evidence", help="Earlier step evidence as step=PASS; repeat."
    ),
) -> None:
    """Plan and check one deployment step. Never merges, ships or deploys by itself."""
    from agency.forge.deployment import execute_deployment_step, plan_deployment

    observed: dict[str, str] = {}
    for item in evidence:
        if "=" not in item:
            console.print(f"[red]invalid evidence: {item} (expected step=PASS)[/red]")
            raise typer.Exit(code=1)
        name, value = item.split("=", 1)
        observed[name.strip()] = value.strip()

    rollback_ref = ""
    if rollback_file:
        from agency.forge.rollback_plan import load_rollback_plan, validate_rollback_plan

        try:
            plan = load_rollback_plan(rollback_file, base_dir=Path.cwd())
        except (OSError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        ok, reasons = validate_rollback_plan(plan)
        if not ok:
            for reason in reasons:
                console.print(f"[red]rollback: {reason}[/red]")
            raise typer.Exit(code=1)
        rollback_ref = rollback_file

    try:
        planned = plan_deployment(
            release,
            target,
            approver=approver,
            rollback_ref=rollback_ref,
            dry_run=dry_run,
        )
        result = execute_deployment_step(planned, step, evidence=observed)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"{result.step}: {result.status} | evidence: {result.evidence_ref} | {result.detail}"
    )
    if result.status == "FAIL":
        raise typer.Exit(code=1)


@forge_app.command("decision-id")
def forge_decision_id(
    task: str = typer.Option(..., "--task", help="Decision packet task id."),
    rubric: str = typer.Option(..., "--rubric", help="Rubric identifier."),
    subject: str = typer.Option(..., "--subject", help="Subject identifier."),
) -> None:
    """Derive a stable decision id. Never approves or records a decision."""
    from agency.forge.governance import make_decision_id

    try:
        decision_id = make_decision_id(task, rubric, subject)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"decision_id: {decision_id}")
    console.print("caveat: identity only; no approval and no audit record")


@forge_app.command("audit-replay")
def forge_audit_replay(
    gold_file: str = typer.Option(..., "--gold-file", help="Human-owned gold set JSON."),
    owner: str = typer.Option(..., "--owner", help="Named human owner of the gold set."),
) -> None:
    """Replay a gold set for an audit. No runner is wired here, so it fails closed."""
    from agency.forge.audit_replay import run_audit_replay
    from agency.forge.gold_set import GoldSet

    try:
        payload = json.loads(Path(gold_file).read_text(encoding="utf-8"))
        gold = GoldSet(**payload)
    except (OSError, ValueError, TypeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    try:
        report = run_audit_replay(gold, owner=owner, runner=None)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"gate: {report.gate} | report_id: {report.report_id}")
    console.print(f"drift: {', '.join(report.drift) or 'none'}")
    for caveat in report.caveats:
        console.print(f"caveat: {caveat}")
    if report.gate != "PASS":
        raise typer.Exit(code=1)


@forge_app.command("pak-sync")
def forge_pak_sync(
    repo: str = typer.Option(
        "", "--repo", help="Optional catalog path; defaults to AGENCY_PAK_CATALOG."
    ),
    apply: bool = typer.Option(False, "--apply"),
    approver: str = typer.Option("", "--approver"),
) -> None:
    """Preview a bring-your-own PAK catalog; --apply installs under a named approver."""
    from agency.factory.pak_catalog import configured_catalog_root, load_pak_catalog

    root = repo.strip() or configured_catalog_root()
    if apply:
        if root is None:
            console.print(
                "[red]PAK catalog is not configured; cannot apply "
                "(set AGENCY_PAK_CATALOG or pass --repo).[/red]"
            )
            raise typer.Exit(code=1)
        from agency.factory.manager import AGENTS_FILE, AGENTS_TOML_FILE, AgentManager
        from agency.factory.pak_catalog import apply_pak_catalog

        try:
            result = apply_pak_catalog(
                root,
                approver=approver,
                manager=AgentManager(path=AGENTS_FILE),
                toml_path=AGENTS_TOML_FILE,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        console.print(
            f"applied: {len(result.applied)} | already_present: {len(result.already_present)} "
            f"| skipped: {len(result.skipped)} | catalog_skipped: {len(result.catalog_skipped)}"
        )
        console.print(
            f"departments: {len(result.departments)} | updated: {len(result.updated)} "
            f"| remapped: {len(result.remapped)}"
        )
        for agent_id, code in result.skipped:
            console.print(f"skipped: {agent_id} ({code})")
        for agent_id, note in result.remapped:
            console.print(f"remapped: {agent_id} ({note})")
        console.print(f"manifest: {AGENTS_FILE}", soft_wrap=True)
        console.print("restart the service to pick up the newly applied agents")
        return
    if root is None:
        console.print(
            "PAK catalog is not configured; nothing to do (set AGENCY_PAK_CATALOG or pass --repo)."
        )
        return
    try:
        report = load_pak_catalog(root)
    except (ValueError, OSError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"repository: {report.root} | agents: {len(report.agents)} | skipped: {len(report.skipped)}"
    )
    for agent in report.agents[:10]:
        console.print(f"- {agent.id} ({agent.domain}): {agent.description[:80]}")
    console.print("dry-run: no agents installed; apply requires a named human decision")


@forge_app.command("adopt")
def forge_adopt(
    repo: Annotated[
        Path, typer.Option("--repo", help="Repository to adopt; pass an absolute path.")
    ],
    write: Annotated[
        bool, typer.Option("--write", help="Write .factory/adapter.yaml (print-only default).")
    ] = False,
) -> None:
    """Inspect a repo and emit an adapter draft. Never overwrites an adapter."""
    from agency.forge.adapter_manifest import AdapterManifest, load_adapter, write_adapter
    from agency.forge.adoption import inspect_repository

    target = repo.resolve()
    try:
        draft = inspect_repository(target)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"repo: {draft.repo_path}")
    console.print(f"languages: {', '.join(draft.languages) or 'none detected'}")
    console.print(f"test: {draft.test_command or 'none detected'}")
    console.print(f"lint: {draft.lint_command or 'none detected'}")
    console.print(
        f"ci: {draft.ci_detected} | readme: {draft.readme_present} | revival: {draft.revival_mode}"
    )
    for item in draft.evidence:
        console.print(f"  - {item}")
    if not write:
        console.print("dry-run: nothing written (pass --write to create the adapter)")
        return
    manifest = AdapterManifest(
        test_command=draft.test_command,
        lint_command=draft.lint_command,
    )
    try:
        path = write_adapter(target, manifest)
    except FileExistsError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    stored = load_adapter(target)
    console.print(
        f"wrote: {path} (test={stored.test_command or 'none'}, "
        f"lint={stored.lint_command or 'none'})"
    )


@forge_app.command("schedule")
def forge_schedule_cmd(
    command: str = typer.Option(..., "--command", help="Command the generated unit would run."),
    schedule: str = typer.Option(..., "--schedule", help="Bounded cron expression or description."),
    description: str = typer.Option(
        "The Agency Forge factory run", "--description", help="Unit description."
    ),
    service_name: str = typer.Option("agency-forge", "--service", help="Service name."),
) -> None:
    """Generate scheduling text only. Never installs, enables or starts a scheduler."""
    from agency.forge.scheduler import SchedulerConfig, generate_schedule

    bundle = generate_schedule(
        SchedulerConfig(
            command=command,
            schedule=schedule,
            description=description,
            service_name=service_name,
        )
    )
    console.print("[cron] " + bundle.cron_line)
    console.print("[timer]\n" + bundle.timer)
    console.print("[service]\n" + bundle.service)
    console.print("generate-only: " + bundle.provenance)


@forge_app.command("load")
def forge_load_cmd(
    jobs: int = typer.Option(64, "--jobs", min=1, help="Bounded synthetic jobs to admit."),
) -> None:
    """Run a synthetic admission probe; never submits real jobs."""
    from agency.forge.load_harness import Admission, format_load_report, run_load_probe

    report = run_load_probe(lambda _job: Admission(accepted=True), max_jobs=jobs)
    console.print(format_load_report(report))


@forge_app.command("promote")
def forge_promote_cmd(
    apprentice: str = typer.Option(..., "--apprentice", help="Named apprentice to promote."),
    approver: str = typer.Option(..., "--approver", help="Named human approver; never self."),
    ledger: str = typer.Option("promotions.jsonl", "--ledger", help="Append-only ledger path."),
    note: str = typer.Option("", "--note", help="Bounded promotion note."),
    rung: str = typer.Option("A1", "--rung", help="Promotion rung: A1, A2 or A3."),
    blueprint: str = typer.Option("", "--blueprint", help="Bounded blueprint reference."),
) -> None:
    """Record a human promotion for an apprentice; never auto-promote."""
    from agency.forge.promotion_ledger import PromotionError, PromotionLedger

    try:
        record = PromotionLedger(ledger).record_promotion(
            apprentice, approver=approver, note=note, rung=rung, blueprint=blueprint
        )
    except PromotionError as exc:
        _fail(f"promotion refused: {exc}")
        return
    console.print(
        f"promoted {record.apprentice} rung={record.rung} by {record.approver} at {record.at}"
    )


@forge_app.command("metrics")
def forge_metrics_cmd(
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
    output_json: bool = typer.Option(False, "--json", help="Emit the metrics as JSON."),
) -> None:
    """Show forge operational metrics (first-pass, rework, verdict mix)."""
    from agency.forge.metrics import compute_metrics, format_metrics

    metrics = compute_metrics(db)
    if output_json:
        _print_json(metrics.model_dump(mode="json"))
        return
    console.print(format_metrics(metrics))


@forge_app.command("seed-metrics")
def forge_seed_metrics(
    db: str = typer.Option("forge_jobs.db", "--db", help="Blacksmith job database path."),
    repo: str = typer.Option(
        ".", "--repo", help="Repository to seed (resolved to an absolute path)."
    ),
    jobs: int = typer.Option(
        3,
        "--jobs",
        "-n",
        min=1,
        max=20,
        help="Number of bounded deterministic local jobs.",
    ),
) -> None:
    """Seed real Forge metrics with local patches (no external agent or paid provider)."""
    import io

    from agency.forge.local_runner import seed_local_metrics

    # Keep stdout machine-readable: Forge logs are discarded, JSON comes last.
    with redirect_stdout(io.StringIO()):
        payload = seed_local_metrics(db, repo, jobs)
    _print_json(payload)


@forge_app.command("calibrate-export")
def forge_calibrate_export(
    db: str = typer.Option("forge_review.db", "--db", help="Review report database path."),
    out: str = typer.Option(
        "forge_calibration.jsonl", "--out", help="Labeling worksheet path (JSONL)."
    ),
) -> None:
    """Export reviewer verdicts for human labeling (gate-calibration runbook).

    Label each exported row by hand (`"correct": true/false` — did the verdict
    match your own judgment on the same diff?), then score the worksheet with
    `forge calibrate-score`. Blocking thresholds are only trustworthy once the
    agreement rate clears the bar; re-run the audit after every rubric edit.
    """
    from agency.forge.reviewer import ReviewStore

    store = ReviewStore(db)
    try:
        reports = store.list_reports()
    finally:
        store.close()
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        for report in reports:
            row = {
                "report_id": report.report_id,
                "created_at": report.created_at.isoformat(),
                "gate": report.gate,
                "score": report.score,
                "threshold": report.threshold,
                "reviewed_sha": report.reviewed_sha,
                "root": report.root,
                "findings": [
                    {
                        "path": f.path,
                        "line": f.line,
                        "rule_id": f.rule_id,
                        "severity": f.severity,
                        "resolved": f.resolved,
                    }
                    for f in report.findings
                ],
                "correct": None,
            }
            fh.write(json.dumps(row) + "\n")
    console.print(f"Exported {len(reports)} verdicts -> {target} (fill 'correct' per row)")


@forge_app.command("calibrate-score")
def forge_calibrate_score(
    labels: str = typer.Option(..., "--labels", help="Labeled worksheet path (JSONL)."),
    min_agreement: float = typer.Option(
        0.75, "--min-agreement", help="Agreement rate below which blocking is not trusted."
    ),
) -> None:
    """Score labeled review verdicts: agreement rate vs the blocking bar."""
    worksheet = Path(labels)
    rows = [
        json.loads(line)
        for line in worksheet.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    labeled = [r for r in rows if isinstance(r.get("correct"), bool)]
    if not labeled:
        console.print("No labeled rows found; set 'correct': true/false per exported verdict.")
        return
    hits = sum(1 for r in labeled if r["correct"])
    agreement = hits / len(labeled)
    console.print(f"Agreement: {agreement:.0%} ({hits}/{len(labeled)} labeled verdicts correct)")
    if agreement >= min_agreement:
        console.print(
            f">= {min_agreement:.0%}: blocking thresholds may stay; re-run after rubric edits."
        )
    else:
        console.print(
            f"< {min_agreement:.0%}: revise the rubric / raise the threshold before trusting"
            " blocking behavior."
        )


# --------------------------------------------------------------------------- #
# Forge: reverse-engineering tool catalog
# --------------------------------------------------------------------------- #


def _publish_shared_tool(name: str, source: Path, tests: Path, approve: bool, tune: bool) -> None:
    from agency.forge.shared_tools import publish

    if not approve:
        raise typer.BadParameter(
            "Review both Python files first. Pass --approve to run and publish trusted code."
        )
    try:
        version = publish(
            name, source.read_text(encoding="utf-8"), tests.read_text(encoding="utf-8"), tune=tune
        )
    except (OSError, ValueError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Published {name} v{version} to the shared agent catalog.")


@capability_app.command("search")
def capability_search(text: str = "", limit: int = 50) -> None:
    """Search all local registries, including drafts and unverified records."""
    from agency.capability.index import CapabilityQuery
    from agency.capability.manager import local_manager

    with redirect_stdout(sys.stderr), local_manager() as manager:
        hits = manager.index().search(
            CapabilityQuery(text=text, limit=limit, include_unverified=True)
        )
    typer.echo(json.dumps([hit.to_dict() for hit in hits], indent=2))


@capability_app.command("evaluate")
def capability_evaluate(kind: str, key: str, version: str) -> None:
    """Check native dependencies, digests, permissions and lifecycle."""
    from agency.capability.manager import local_manager

    with redirect_stdout(sys.stderr), local_manager() as manager:
        result = manager.evaluate(kind, key, version)
    typer.echo(json.dumps(result, indent=2))
    if result["status"] != "PASSED":
        raise typer.Exit(1)


def _apply_capability(path: Path, evolve: bool, approve: bool) -> None:
    from agency.capability.manager import Change, local_manager

    try:
        change = Change.model_validate_json(path.read_bytes())
        with redirect_stdout(sys.stderr), local_manager() as manager:
            result = manager.apply(change, evolve=evolve, approve=approve)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result))


@capability_app.command("create")
def capability_create(path: Path, approve: bool = typer.Option(False, "--approve")) -> None:
    """Create a local capability from JSON. Only trusted Python tools need --approve."""
    _apply_capability(path, False, approve)


@capability_app.command("evolve")
def capability_evolve(path: Path, approve: bool = typer.Option(False, "--approve")) -> None:
    """Add a new version from a complete replacement specification."""
    _apply_capability(path, True, approve)


@capability_app.command("attest")
def capability_attest(
    kind: str,
    key: str,
    version: str,
    approver: str = typer.Option("local-owner", "--approver"),
    decision_ref: str = typer.Option("local-cli-attestation", "--decision-ref"),
    evidence_ref: str = typer.Option("local-cli-review", "--evidence-ref"),
    approve: bool = typer.Option(False, "--approve"),
) -> None:
    """Issue a governed PublicationAttestation for a PUBLISHED capability."""
    from agency.capability.attestation import AttestationError
    from agency.capability.contract import CapabilityError
    from agency.capability.manager import local_manager

    auth = (lambda _actor, perm: perm == "capability.publish") if approve else None
    try:
        with redirect_stdout(sys.stderr), local_manager(attestation_authorizer=auth) as manager:
            result = manager.attest(
                kind,
                key,
                version,
                approver=approver,
                decision_ref=decision_ref,
                evidence_ref=evidence_ref,
            )
    except (AttestationError, CapabilityError, ValueError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, indent=2))


@forge_app.command("build-tool")
def forge_build_tool(
    name: str, source: Path, tests: Path, approve: bool = typer.Option(False, "--approve")
) -> None:
    """Build and publish a trusted shared_NAME Python tool after Forge verification."""
    _publish_shared_tool(name, source, tests, approve, False)


@forge_app.command("tune-tool")
def forge_tune_tool(
    name: str, source: Path, tests: Path, approve: bool = typer.Option(False, "--approve")
) -> None:
    """Verify and publish a revised implementation of an existing shared tool."""
    _publish_shared_tool(name, source, tests, approve, True)


@forge_app.command("shared-tools")
def forge_shared_tools() -> None:
    """List published tool names, revisions and digests."""
    from agency.forge.shared_tools import inventory

    for name, version, digest in inventory():
        typer.echo(f"{name} v{version} {digest}")


@forge_app.command("tools")
def forge_tools(
    category: str = typer.Option("", "--category", "-c", help="Filter by category."),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """List reverse-engineering tools and whether they are installed."""
    tools = list_tools()
    if category:
        tools = [t for t in tools if t.category == category]
    if output_json:
        _print_json(
            [
                {
                    "name": t.name,
                    "category": t.category,
                    "command": t.command,
                    "available": is_available(t),
                    "install": t.install,
                }
                for t in tools
            ]
        )
        return
    table = _table("Forge tools", ["Name", "Category", "Command", "Status", "Install if missing"])
    for t in tools:
        status = "installed" if is_available(t) else "MISSING"
        table.add_row(
            t.name,
            t.category,
            t.command or "(none)",
            status,
            t.install if not is_available(t) else "",
        )
    console.print(table)


@forge_app.command("tool")
def forge_tool(
    name: str = typer.Argument(..., help="Tool name from `forge tools`."),
) -> None:
    """Show how to install/use a tool (Forge never auto-installs)."""
    spec = get_tool(name)
    if spec is None:
        _fail(f"unknown tool: {name}")
        return
    console.print(f"[bold]{spec.name}[/bold] ({spec.category})")
    console.print(f"Command: {spec.command or '(none)'}")
    console.print(f"Available: {'yes' if is_available(spec) else 'no'}")
    console.print(f"Install: {spec.install}")
    if spec.args_hint:
        console.print(f"Example: {spec.args_hint}")
    if not is_available(spec):
        console.print("[yellow]Tool not installed. Install it manually, then re-run.[/yellow]")
        raise typer.Exit(1)


# --------------------------------------------------------------------------- #
# Loop: deterministic autonomous Ralph-style loop
# --------------------------------------------------------------------------- #


def _make_worker(name: str, model: str | None, timeout_s: int) -> ExternalWorker:
    key = name.lower()
    if key == "opencode":
        return OpencodeWorker(model=model, timeout_s=timeout_s)
    if key == "hermes":
        return HermesWorker(model=model, timeout_s=timeout_s)
    if key in {"claude", "claudecode", "claude-code"}:
        return ClaudeCodeWorker(timeout_s=timeout_s)
    if key == "codex":
        return CodexWorker(model=model, timeout_s=timeout_s)
    if key == "pi":
        return PiWorker(timeout_s=timeout_s)
    if key == "cursor":
        return CursorWorker(timeout_s=timeout_s)
    raise typer.BadParameter(
        f"unsupported worker: {name} (opencode|hermes|claudecode|codex|pi|cursor)"
    )


@forge_app.command("ship")
def forge_ship(
    worktree_root: Path = typer.Option(..., "--worktree-root"),  # noqa: B008
    target_branch: str = typer.Option(..., "--target-branch"),
    pipeline_gate: str = typer.Option("FAIL", "--pipeline-gate"),
    smoke_gate: str = typer.Option("FAIL", "--smoke-gate"),
    approved: bool = typer.Option(False, "--approved", help="Explicit human approval."),
    proof_log: Path | None = typer.Option(None, "--proof-log"),  # noqa: B008
    repo_root: Path | None = typer.Option(None, "--repo-root"),  # noqa: B008
    changed_path: list[str] = typer.Option(  # noqa: B008
        (), "--changed-path", help="Changed path for human-gate attestation; repeat for more."
    ),
    approval_file: str = typer.Option(
        "", "--approval-file", help="JSON approval records to attest."
    ),
    output_json: bool = typer.Option(False, "--json"),
) -> None:
    """Locally fast-forward merge a PASS worktree branch (never releases)."""

    from agency.forge.ship import ship_branch

    yolo = os.environ.get("AGENCY_YOLO") == "1"
    approval_source = "explicit" if approved else ("yolo" if yolo else "")
    if not approval_source:
        _fail("ship requires explicit --approved (or audited -yolo); no merge performed")
    if pipeline_gate.upper() != "PASS" or smoke_gate.upper() != "PASS":
        _fail("ship requires both pipeline and smoke gates to be PASS")

    approvals: object = None
    if approval_file:
        import json

        approvals = json.loads(Path(approval_file).read_text(encoding="utf-8"))
    report = ship_branch(
        str(worktree_root),
        target_branch,
        pipeline_gate=pipeline_gate.upper(),
        smoke_gate=smoke_gate.upper(),
        approved=True,
        proof_log=str(proof_log) if proof_log else None,
        repo_root=str(repo_root) if repo_root else None,
        changed_paths=tuple(changed_path),
        approvals=approvals,
    )
    receipt = report.model_dump(mode="json")
    receipt["approval_source"] = approval_source
    receipt["yolo_audited"] = yolo
    if output_json:
        _print_json(receipt)
    else:
        console.print(f"Ship gate: {report.gate} (report {report.report_id})")
    if report.gate != "PASS":
        raise typer.Exit(code=1)


def _print_loop_result(result: Any, *, output_json: bool) -> None:
    if output_json:
        _print_json(result.model_dump(mode="json"))
        return
    style = (
        "green"
        if result.status == "COMPLETED"
        else ("yellow" if result.status == "PAUSED" else "red")
    )
    console.print(f"Loop status: [{style}]{result.status}[/{style}]")
    console.print(f"Iterations: {result.iterations}")
    console.print(
        f"Items: {result.items_done} done, {result.items_blocked} blocked, "
        f"{result.items_pending} pending"
    )
    console.print(f"Cost: ${result.cost_usd:.4f}")
    if result.detail:
        console.print(f"Detail: {result.detail}")


@loop_app.command("run")
def loop_run(
    goal_source: str = typer.Argument(
        ..., help="GOAL.md/fix_plan.md dir, PRD file, or gh:owner/repo."
    ),
    repo: str = typer.Option("", "--repo", "-r", help="Git repo root (default: cwd)."),
    worker: str = typer.Option(
        "opencode", "--worker", "-w", help="opencode|hermes|claudecode|codex|pi|cursor."
    ),
    model: str | None = typer.Option(
        "opencode/muse-ember-1.1-free", "--model", "-m", help="Model for the worker."
    ),
    session_id: str = typer.Option("agency-loop", "--session-id", help="Loop session id."),
    db: str = typer.Option("loop.db", "--db", help="Loop state database path."),
    max_hours: float | None = typer.Option(None, "--max-hours", help="Optional wall-clock cap."),
    max_iterations: int | None = typer.Option(
        None, "--max-iterations", help="Optional iteration cap."
    ),
    max_cost: float | None = typer.Option(None, "--max-cost", help="Optional cost cap (USD)."),
    worker_timeout: int = typer.Option(
        7200, "--worker-timeout", help="Per-iteration worker timeout (s)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Run gates but do not commit."),
    run_tests: bool = typer.Option(True, "--run-tests/--no-run-tests"),
    run_review: bool = typer.Option(True, "--run-review/--no-run-review"),
    output_json: bool = typer.Option(False, "--json", help="Emit the loop result as JSON."),
) -> None:
    """Run the autonomous loop until the queue is done, a budget fires, or you stop it."""
    if repo == "":
        repo = "."
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        _fail(f"repo not found: {repo_path}")
        return
    try:
        items = load_queue(goal_source)
    except (FileNotFoundError, ValueError) as exc:
        _fail(str(exc))
        return
    if not items:
        _fail(f"no work items found in: {goal_source}")
        return
    try:
        worker_obj = _make_worker(worker, model, worker_timeout)
    except typer.BadParameter as exc:
        _fail(str(exc))
        return

    worker_obj.name = striker_label(worker_obj)

    config = LoopConfig(
        session_id=session_id,
        goal=goal_source,
        repo=str(repo_path),
        worker=worker_obj.name,
        budgets=LoopBudgets(
            max_hours=max_hours,
            max_iterations=max_iterations,
            max_cost_usd=max_cost,
        ),
        dry_run=dry_run,
    )
    gate = ForgeGateRunner(run_tests=run_tests, run_review=run_review)
    store = LoopStore(db)
    driver = LoopDriver(config, store, worker_obj, gate, items)

    def _on_sigint(signum: int, frame: Any) -> None:
        console.print("\n[yellow]Stop requested; finishing current iteration...[/yellow]")
        driver.request_stop()

    previous = signal.signal(signal.SIGINT, _on_sigint)
    try:
        result = driver.run()
    except Exception as exc:  # noqa: BLE001 - surface the failure, keep state
        _fail(f"loop failed: {type(exc).__name__}: {exc}")
        return
    finally:
        signal.signal(signal.SIGINT, previous)
        store.close()
    _print_loop_result(result, output_json=output_json)


@loop_app.command("resume")
def loop_resume(
    session_id: str = typer.Option("agency-loop", "--session-id", help="Loop session id."),
    repo: str = typer.Option("", "--repo", "-r", help="Git repo root (default: cwd)."),
    worker: str = typer.Option(
        "opencode", "--worker", "-w", help="opencode|hermes|claudecode|codex|pi|cursor."
    ),
    model: str | None = typer.Option(
        "opencode/muse-ember-1.1-free", "--model", "-m", help="Model for the worker."
    ),
    db: str = typer.Option("loop.db", "--db", help="Loop state database path."),
    worker_timeout: int = typer.Option(7200, "--worker-timeout"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    run_tests: bool = typer.Option(True, "--run-tests/--no-run-tests"),
    run_review: bool = typer.Option(True, "--run-review/--no-run-review"),
    output_json: bool = typer.Option(False, "--json"),
) -> None:
    """Resume a paused loop session from its persisted state."""
    if repo == "":
        repo = "."
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        _fail(f"repo not found: {repo_path}")
        return
    store = LoopStore(db)
    try:
        state = store.load(session_id)
        if state is None:
            _fail(f"no loop session: {session_id}")
            return
        try:
            worker_obj = _make_worker(worker, model, worker_timeout)
        except typer.BadParameter as exc:
            _fail(str(exc))
            return
        worker_obj.name = striker_label(worker_obj)
        config = LoopConfig(
            session_id=session_id,
            goal=state.goal,
            repo=str(repo_path),
            branch=state.branch or "agency-loop",
            worker=worker_obj.name,
            budgets=state.budgets,
            dry_run=dry_run,
        )
        gate = ForgeGateRunner(run_tests=run_tests, run_review=run_review)
        driver = LoopDriver(config, store, worker_obj, gate)

        def _on_sigint(signum: int, frame: Any) -> None:
            console.print("\n[yellow]Stop requested; finishing current iteration...[/yellow]")
            driver.request_stop()

        previous = signal.signal(signal.SIGINT, _on_sigint)
        try:
            result = driver.run()
        except Exception as exc:  # noqa: BLE001
            _fail(f"loop failed: {type(exc).__name__}: {exc}")
            return
        finally:
            signal.signal(signal.SIGINT, previous)
        _print_loop_result(result, output_json=output_json)
    finally:
        store.close()


@loop_app.command("status")
def loop_status(
    session_id: str = typer.Option("agency-loop", "--session-id", help="Loop session id."),
    db: str = typer.Option("loop.db", "--db", help="Loop state database path."),
    output_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    """Show the persisted state of a loop session."""
    store = LoopStore(db)
    try:
        state = store.load(session_id)
        if state is None:
            _fail(f"no loop session: {session_id}")
            return
        if output_json:
            _print_json(state.model_dump(mode="json"))
            return
        style = {"COMPLETED": "green", "PAUSED": "yellow", "RUNNING": "cyan"}.get(
            state.status, "red"
        )
        console.print(f"Session: {state.session_id}")
        console.print(f"Status: [{style}]{state.status}[/{style}]")
        console.print(f"Goal: {state.goal}")
        console.print(f"Worker: {state.worker}  Branch: {state.branch}")
        console.print(f"Iterations: {state.iteration}  Cost: ${state.cost_usd:.4f}")
        table = _table("Items", ["Id", "Status", "Attempts", "Title"])
        for item in state.queue:
            table.add_row(item.id, item.status, str(item.attempts), item.title)
        console.print(table)
        if state.detail:
            console.print(f"Detail: {state.detail}")
    finally:
        store.close()


@app.command("tui")
def tui(
    yolo: bool = typer.Option(False, "-yolo", "--yolo", help="Bypass human approvals (audited)."),
    model: str | None = typer.Option(None, "--model", "-m", help="LLM model override."),
    server_url: str = typer.Option(DEFAULT_SERVER_URL, "--server-url", "-u"),
) -> None:
    """Launch the Agency TUI (Claude-Code-style terminal UI)."""
    if yolo:
        os.environ["AGENCY_YOLO"] = "1"
    from agency.tui.agency_app import run_agency_tui

    run_agency_tui(yolo=yolo, model=model, server_url=server_url)


def _unified_launch(argv: list[str], *, workspace: str) -> None:
    """Route one interactive entry through the unified launcher (T01).

    Configuration errors exit 2 before any legacy flag stripping or
    environment mutation.
    """
    from agency.ui import launcher

    try:
        request = launcher.parse_launch_request(argv, workspace=workspace)  # type: ignore[arg-type]
        launcher.create_application(request).run()
    except launcher.LaunchConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _unified_switch() -> bool:
    """Read the rollout switch; an invalid value is a configuration error."""
    from agency.ui import launcher

    try:
        return launcher.unified_enabled()
    except launcher.LaunchConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def _prefer_plain_output_when_piped() -> None:
    """Piped output stays machine-clean even on FORCE_COLOR CI runners."""
    isatty = getattr(sys.stdout, "isatty", None)
    try:
        piped = not isatty() if callable(isatty) else True
    except Exception:  # noqa: BLE001 - a broken stream check must not break the CLI
        piped = True
    if piped:
        os.environ["NO_COLOR"] = "1"
        for var in ("FORCE_COLOR", "CLICOLOR_FORCE", "PY_COLORS"):
            os.environ.pop(var, None)
        # Typer snapshots FORCE_TERMINAL at import (GITHUB_ACTIONS forces it
        # on); env changes above cannot undo that, so flip it directly.
        from typer import rich_utils

        rich_utils.FORCE_TERMINAL = False


def main() -> None:
    """Console-script entry point (``agency = agency.cli:main``)."""
    argv = sys.argv[1:]
    if _unified_switch():
        help_requested = any(arg in ("-h", "--help", "help") for arg in argv)
        if argv and argv[0] == "tui" and not help_requested:
            # Same request as a bare launch; legacy flags are rejected here
            # before they can mutate the environment.
            _unified_launch(argv[1:], workspace="agency")
            return
        if not argv and sys.stdin.isatty():
            _unified_launch([], workspace="agency")
            return
    yolo = False
    rest: list[str] = []
    for arg in argv:
        if arg in ("-yolo", "--yolo"):
            yolo = True
            os.environ["AGENCY_YOLO"] = "1"
        else:
            rest.append(arg)
    if not rest and sys.stdin.isatty():
        from agency.tui.agency_app import run_agency_tui

        run_agency_tui(yolo=yolo)
        return
    _prefer_plain_output_when_piped()
    app(args=rest if rest != argv else None)


if __name__ == "__main__":
    main()


@app.command("consensus-abci-host")
def consensus_abci_host(
    genesis: str = typer.Option(..., "--genesis", help="Path to genesis.json."),
    peer_id: str = typer.Option(..., "--peer-id", help="This node's peer id."),
    port: int = typer.Option(26658, "--port", help="TCP port to bind."),
    host: str = typer.Option("127.0.0.1", "--host", help="Interface to bind."),
    peer_log: str | None = typer.Option(
        None, "--peer-log", help="Optional PeerLog path for durable results."
    ),
) -> None:
    """Run the ABCI socket host for CometBFT."""
    from agency.consensus.abci.host import ABCIHost
    from agency.consensus.app import AgencyApplication
    from agency.consensus.genesis import load_genesis

    try:
        membership = load_genesis(genesis)
    except (ValueError, OSError) as exc:
        _fail(f"invalid genesis: {exc}")

    app = AgencyApplication(membership)

    log = None
    adapter = None
    if peer_log:
        from agency.consensus.actions import ActionRegistry
        from agency.consensus.block_adapter import BlockEngineAdapter
        from agency.consensus.grants import GrantLedger
        from agency.peers.identities import PeerIdentity
        from agency.peers.log import PeerLog

        log = PeerLog(
            peer_log,
            peer_id=peer_id,
            genesis={
                "epoch": membership.epoch,
                "membership_root": membership.root,
                "policy_version": membership.policy_version,
            },
            expected_genesis_root=membership.root,
            check_same_thread=False,
        )
        log.open()
        key_path = Path(peer_log).with_name("issuer.key")
        if not key_path.exists():
            _fail(f"missing issuer key file: {key_path}")
        import base64

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        raw = base64.b64decode(key_path.read_text(encoding="utf-8").strip())
        issuer = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))
        ledger = GrantLedger(membership=membership)
        registry = ActionRegistry()
        adapter = BlockEngineAdapter(
            app=app,
            ledger=ledger,
            issuer=issuer,
            membership=membership,
            logs={peer_id: log},
            registry=registry,
            affected_consumers=[],
            bft_time_ms=0,
        )

    abci_host = ABCIHost(app, host=host, port=port)
    abci_host.start()
    console.print(f"[green]ABCI host listening[/green] on {host}:{abci_host.port}")

    if adapter is not None and log is not None:

        def on_block(result: Any, ctx: Any) -> None:
            adapter.process_result(result, ctx, {}, [])

        abci_host.on_block = on_block

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        abci_host.stop()
        if log is not None:
            try:
                log.close()
            except Exception:  # noqa: BLE001
                console.print("[dim]peer log close failed[/dim]")
        console.print("[yellow]ABCI host stopped[/yellow]")


@app.command("consensus-sign-proposal")
def consensus_sign_proposal(
    genesis: str = typer.Option(..., "--genesis", help="Path to genesis.json."),
    key: str = typer.Option(..., "--key", help="Base64 raw Ed25519 private key."),
    action: str = typer.Option("echo", "--action"),
    resource: str = typer.Option("res", "--resource"),
    output_json: bool = typer.Option(False, "--json"),
) -> None:
    """Build a signed proposal envelope (dev helper)."""
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from agency.consensus.genesis import load_genesis
    from agency.peers.identities import PeerIdentity
    from agency.peers.proposal_builder import build_proposal_envelope

    membership = load_genesis(genesis)
    raw = base64.b64decode(key.strip())
    issuer = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))
    wire = build_proposal_envelope(
        issuer, membership, action_type=action, resource=resource, params={}
    )
    if output_json:
        _print_json({"wire_hex": wire.hex()})
    else:
        console.print(wire.hex())


@app.command("consensus-sign-ballot")
def consensus_sign_ballot(
    genesis: str = typer.Option(..., "--genesis", help="Path to genesis.json."),
    key: str = typer.Option(..., "--key", help="Base64 raw Ed25519 private key."),
    proposal_id: str = typer.Option(..., "--proposal-id"),
    decision: str = typer.Option("approve", "--decision"),
    seq: int = typer.Option(1, "--seq"),
    output_json: bool = typer.Option(False, "--json"),
) -> None:
    """Build a signed ballot envelope (dev helper)."""
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from agency.consensus.genesis import load_genesis
    from agency.peers.authority import PeerAuthority
    from agency.peers.identities import PeerIdentity
    from agency.peers.proposal_builder import build_ballot_wire

    membership = load_genesis(genesis)
    raw = base64.b64decode(key.strip())
    issuer = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))
    authority = PeerAuthority(membership)
    wire = build_ballot_wire(
        authority, issuer, proposal_id=proposal_id, decision=decision, monotonic_seq=seq
    )
    if output_json:
        _print_json({"wire_hex": wire.hex()})
    else:
        console.print(wire.hex())


@app.command("consensus-sign-grant")
def consensus_sign_grant(
    genesis: str = typer.Option(..., "--genesis", help="Path to genesis.json."),
    key: str = typer.Option(..., "--key", help="Base64 raw Ed25519 private key."),
    task_id: str = typer.Option(
        ..., "--task-id", help="Exact HTTP scope, e.g. 'GET /v1/governance/proposals', or READ."
    ),
    proposal_id: str = typer.Option(..., "--proposal-id", help="Proposal the grant cites."),
    issued_at_ms: int = typer.Option(
        1000, "--issued-at-ms", help="Issued BFT time in ms (server pins this via env)."
    ),
    expires_at_ms: int = typer.Option(
        61000, "--expires-at-ms", help="Expiry BFT time in ms (max lifetime 1h)."
    ),
    output_json: bool = typer.Option(False, "--json"),
) -> None:
    """Build a signed, task-scoped grant for X-Agency-Grant (dev helper).

    The private key never leaves this machine; only the signed grant payload
    (public fields + signatures) is printed. Paste the base64 line as the
    X-Agency-Grant header value.
    """
    import base64
    import json as _json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from agency.consensus.genesis import load_genesis
    from agency.consensus.grants import GrantLedger
    from agency.peers.identities import PeerIdentity

    membership = load_genesis(genesis)
    raw = base64.b64decode(key.strip())
    issuer = PeerIdentity.from_private_key(Ed25519PrivateKey.from_private_bytes(raw))
    grant = GrantLedger(membership=membership).issue(
        issuer,
        proposal_id=proposal_id,
        task_id=task_id,
        issued_at_ms=issued_at_ms,
        expires_at_ms=expires_at_ms,
        affected_consumers=[],
    )
    if grant.attestation is None:
        _fail("issued grant has no affected-set attestation; a grant header requires one")
    payload = {
        "proposal_id": grant.proposal_id,
        "task_id": grant.task_id,
        "issuer_peer_id": grant.issuer_peer_id,
        "membership_epoch": grant.membership_epoch,
        "membership_root": grant.membership_root,
        "nonce": grant.nonce,
        "issued_at_ms": grant.issued_at_ms,
        "expires_at_ms": grant.expires_at_ms,
        "affected_consumers": list(grant.affected_consumers),
        "attestation": {
            "attestor_peer_id": grant.attestation.attestor_peer_id,
            "signature": grant.attestation.signature.hex(),
        },
        "signature": grant.signature.hex(),
    }
    header = base64.b64encode(_json.dumps(payload).encode("utf-8")).decode("ascii")
    if output_json:
        _print_json({"grant_header": header})
    else:
        console.print(header)
