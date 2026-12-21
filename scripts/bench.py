#!/usr/bin/env python
"""Performance baseline harness for The Agency (Phase 4).

Stdlib only. Every target warms up, then records >= 7 trials and reports the
median and p95 (linear-interpolated) in milliseconds plus min/max. Absolute
numbers are load-sensitive on a shared host: compare medians across repeated
runs, never trust a single run.

Usage:
  python scripts/bench.py                  # every quick target
  python scripts/bench.py --only sqlite    # one target (repeatable or comma-separated)
  python scripts/bench.py --list
  python scripts/bench.py --json out.json
  python scripts/bench.py --only gui-build # opt-in: seconds-scale, restores the tracked bundle

The harness is hermetic: temp databases, :memory: stores, echo LLM, no network.
It refuses to run when ``agency`` does not resolve inside this checkout.

Exit codes: 0 every selected target was measured; 1 a target could not be
measured; 2 usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

_ENV_OVERRIDES = {
    # Keep the developer's .env and runtime databases out of the measurement.
    "PYTHON_DOTENV_DISABLED": "1",
    "AGENCY_BETA_MODE": "0",
    "AGENCY_LLM_PROVIDER": "echo",
    "AGENCY_LLM_MODEL": "echo",
    "AGENCY_LLM_BASE_URL": "",
    "AGENCY_LLM_API_KEY": "",
    "AGENCY_LLM_API_KEYS": "",
    "AGENCY_FORGE_REVIEW_API_KEYS": "",
    "AGENCY_LOG_LEVEL": "WARNING",
    "TELEGRAM_BOT_TOKEN": "",
    "TELEGRAM_ALLOWED_USER_IDS": "",
}


class TargetUnavailable(RuntimeError):
    """A target cannot be measured honestly on this host."""


@dataclass
class Options:
    warmups: int = 2
    trials: int = 7
    verbose: bool = False


@dataclass
class TargetResult:
    name: str
    metrics: dict[str, list[float]] = field(default_factory=dict)
    status: str = "MEASURED"
    reason: str = ""
    note: str = ""


@dataclass(frozen=True)
class Target:
    name: str
    description: str
    run: Callable[[Options], TargetResult]
    opt_in: bool = False


# --------------------------------------------------------------------------- #
# Environment and source-tree pinning
# --------------------------------------------------------------------------- #


def _prepare_environment() -> Path:
    """Point every runtime database at a throwaway directory (before imports)."""
    tmp = Path(tempfile.mkdtemp(prefix="agency-bench-"))
    os.environ.update(_ENV_OVERRIDES)
    os.environ.update(
        {
            "AGENCY_MEMORY_DB_PATH": str(tmp / "memory.db"),
            "AGENCY_EVIDENCE_DB_PATH": str(tmp / "evidence.db"),
            "AGENCY_AUDIT_DB_PATH": str(tmp / "audit.db"),
            "AGENCY_SKILL_DB_PATH": str(tmp / "skills.db"),
            "LATTICE_BACKEND": "sqlite",
            "LATTICE_SQLITE_PATH": str(tmp / "lattice.db"),
        }
    )
    return tmp


def _pin_source_tree() -> None:
    """Make ``agency`` resolve to this checkout, and refuse to measure another."""
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    parts = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if not parts or parts[0] != src:
        os.environ["PYTHONPATH"] = os.pathsep.join([src, *parts])
    import agency

    resolved = Path(agency.__file__).resolve()
    if not resolved.is_relative_to(ROOT):
        raise SystemExit(
            f"bench: refusing to measure a foreign tree: agency resolved to {resolved}"
            f" (expected a path under {ROOT})"
        )


@contextlib.contextmanager
def _quiet(opts: Options):
    """Drop target log noise unless --verbose (tracebacks still surface after)."""
    if opts.verbose:
        yield
        return
    with (
        open(os.devnull, "w", encoding="utf-8") as sink,
        contextlib.redirect_stdout(sink),
        contextlib.redirect_stderr(sink),
    ):
        yield


# --------------------------------------------------------------------------- #
# Measurement helpers
# --------------------------------------------------------------------------- #


def _measure_sync(
    metric: str, fn: Callable[[], Any], opts: Options, out: dict[str, list[float]]
) -> None:
    for _ in range(opts.warmups):
        fn()
    samples: list[float] = []
    for _ in range(opts.trials):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    out[metric] = samples


def _measure_value(
    metric: str, fn: Callable[[], float], opts: Options, out: dict[str, list[float]]
) -> None:
    """Like _measure_sync, but fn returns milliseconds and we record seconds."""
    for _ in range(opts.warmups):
        fn()
    samples: list[float] = []
    for _ in range(opts.trials):
        samples.append(fn() / 1000.0)
    out[metric] = samples


async def _measure_async(
    metric: str, fn: Callable[[], Any], opts: Options, out: dict[str, list[float]]
) -> None:
    for _ in range(opts.warmups):
        await fn()
    samples: list[float] = []
    for _ in range(opts.trials):
        started = time.perf_counter()
        await fn()
        samples.append(time.perf_counter() - started)
    out[metric] = samples


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (numpy-style) over the samples."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * pct / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _summary(samples: list[float]) -> dict[str, float]:
    ms = [value * 1000.0 for value in samples]
    return {
        "median_ms": statistics.median(ms),
        "p95_ms": _percentile(ms, 95.0),
        "min_ms": min(ms),
        "max_ms": max(ms),
    }


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #

_IMPORT_SNIPPET = """
from time import perf_counter
import importlib
import typer.main

started = perf_counter()
module = importlib.import_module("agency.cli.main")
typer.main.get_command(module.app)
print((perf_counter() - started) * 1000.0)
"""


def _target_cli_startup(opts: Options) -> TargetResult:
    """In-process import + typer command assembly, and `agency --help` end-to-end."""
    result = TargetResult("cli-startup")

    def import_sample() -> float:
        proc = subprocess.run(
            [sys.executable, "-c", _IMPORT_SNIPPET],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=180,
            check=True,
        )
        return float(proc.stdout.strip())

    def help_sample() -> None:
        subprocess.run(
            [sys.executable, "-c", "from agency.cli.main import main; main()", "--help"],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=True,
        )

    _measure_value("import", import_sample, opts, result.metrics)
    _measure_sync("help-e2e", help_sample, opts, result.metrics)
    result.note = (
        "'import' = in-process import + typer command assembly (child reports its own "
        "perf_counter, interpreter startup excluded); 'help-e2e' = subprocess wall time"
    )
    return result


def _target_butler_message(opts: Options) -> TargetResult:
    """ButlerService.handle_message_turn with a scripted dispatcher double."""
    from types import SimpleNamespace

    from agency.agents.executor import ExecutionResult, ExecutionStatus
    from agency.butler.config import ButlerConfig
    from agency.butler.service import ButlerService
    from agency.kernel.identity import Agent
    from agency.kernel.tasks import TaskStatus
    from agency.memory.service.item_store import MemoryStore

    completed = ExecutionResult(
        task_id="task-1", status=ExecutionStatus.COMPLETED, output="hello world", attempts=1
    )

    class _StubOrchestrator:
        """Dispatcher-shaped double: waiting yields the scripted worker outcome."""

        has_dispatcher = True

        async def submit_task(self, **kwargs: Any) -> SimpleNamespace:
            _ = kwargs
            return SimpleNamespace(task_id="task-1", title="t")

        async def wait_task_result(
            self, task_id: str, *, timeout: float | None = None
        ) -> SimpleNamespace:
            _ = (task_id, timeout)
            return SimpleNamespace(
                status=TaskStatus.COMPLETED,
                output={"summary": completed.output, "assessment": None},
            )

    class _BenchButler(ButlerService):
        """Same overrides as tests/test_beta_failure_integrity.py::_patch_service."""

        async def route(self, message: str, context: dict[str, Any]) -> Agent:
            _ = (message, context)
            return Agent(name="general-agent", domain="general", capabilities=["general"])

        async def _audit_append(self, **kwargs: Any) -> None:
            _ = kwargs

        async def _recall_history(self, sender: str, message: str) -> str:
            _ = (sender, message)
            return ""

        async def _store_turn(
            self, sender: str, agent_: Agent, message: str, response: str
        ) -> None:
            _ = (sender, agent_, message, response)

    service = _BenchButler(
        config=ButlerConfig(timeout=60.0),
        orchestrator=_StubOrchestrator(),  # type: ignore[arg-type]
        memory_store=MemoryStore(":memory:"),
    )
    service._started = True
    service._seeded = True

    result = TargetResult("butler-message")

    async def _main() -> None:
        await _measure_async(
            "handle_message_turn",
            lambda: service.handle_message_turn("hello", "tester", {}, memory_enabled=False),
            opts,
            result.metrics,
        )

    asyncio.run(_main())
    result.note = (
        "one trial = handle_message_turn (route -> submit -> wait -> compose) with stubbed "
        "orchestrator and patched persistence/audit; service construction excluded"
    )
    return result


def _target_dispatch(opts: Options) -> TargetResult:
    """Orchestrator task dispatch: submit + wait on a trivial task."""
    from agency.orchestrator import AgencyOrchestrator

    result = TargetResult("dispatch")

    async def _main() -> None:
        orchestrator = AgencyOrchestrator()
        await orchestrator.start()
        try:
            await orchestrator.start_dispatcher()
            agent = await orchestrator.register_agent(
                name="bench-agent", domain="bench", capabilities=["general"]
            )

            async def sample() -> None:
                task = await orchestrator.submit_task(
                    title="bench task", description="echo this", agent_id=agent.id
                )
                final = await orchestrator.wait_task_result(task.task_id, timeout=120)
                if final.status.value != "completed":
                    raise RuntimeError(f"dispatch did not complete: {final.status}")

            await _measure_async("submit+wait", sample, opts, result.metrics)
        finally:
            await orchestrator.stop()

    asyncio.run(_main())
    result.note = (
        "setup (orchestrator start, dispatcher, agent registration) excluded; one trial = "
        "submit_task + wait_task_result for a trivial echo task"
    )
    return result


def _target_tool_execution(opts: Options) -> TargetResult:
    """ToolDriver.run with a fake LLM and registry (one tool iteration)."""
    from agency.tools.base import ToolContext, ToolResult, ToolSpec
    from agency.tools.driver import ToolDriver

    class _FakeLLM:
        def __init__(self, responses: list[Any]) -> None:
            self._responses = list(responses)

        async def generate(self, prompt: str, context: dict[str, Any] | None = None) -> str:
            assert self._responses, "FakeLLM ran out of scripted responses"
            _ = (prompt, context)
            return self._responses.pop(0)

    class _FakeRegistry:
        def __init__(self) -> None:
            self._handlers: dict[str, Any] = {}

        def add(self, name: str, handler: Any = None) -> ToolSpec:
            spec = ToolSpec(name=name, description="fake", parameters={})
            self._handlers[name] = (spec, handler)
            return spec

        def list_specs(self) -> list[ToolSpec]:
            return [spec for spec, _ in self._handlers.values()]

        async def call(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            _ = ctx
            if name not in self._handlers:
                return ToolResult(tool=name, ok=False, error=f"unknown tool: {name}")
            _, handler = self._handlers[name]
            if handler is None:
                return ToolResult(tool=name, ok=True, output={"echo": args})
            outcome = handler(args)
            if isinstance(outcome, ToolResult):
                if not outcome.tool:
                    outcome.tool = name
                return outcome
            return ToolResult(tool=name, ok=True, output=outcome)

    context = ToolContext(agent_id="agent-1", task_id="bench-task")
    result = TargetResult("tool-execution")

    async def sample() -> None:
        registry = _FakeRegistry()
        registry.add(
            "web_search",
            handler=lambda args: ToolResult(
                tool="web_search",
                ok=True,
                output={"results": ["r1"]},
                evidence={"urls": ["https://example.com/a"]},
            ),
        )
        llm = _FakeLLM(['{"action": {"name": "web_search", "args": {}}}', '{"final": "done"}'])
        driver = ToolDriver(registry, llm)
        outcome = await driver.run("task", "sys", context)
        if outcome.status != "completed":
            raise RuntimeError(f"tool driver did not complete: {outcome.status}")

    async def _main() -> None:
        await _measure_async("run", sample, opts, result.metrics)

    asyncio.run(_main())
    result.note = "one trial = one ToolDriver.run turn: LLM tool call + tool execution + final"
    return result


def _target_memory_retrieval(opts: Options) -> TargetResult:
    """MemoryStore(:memory:) store + search round-trip."""
    from agency.memory.service.item_store import MemoryStore
    from agency.memory.service.types import MemoryItem, MemoryQuery

    result = TargetResult("memory-retrieval")

    async def sample() -> None:
        store = MemoryStore(":memory:")
        await store.initialize()
        try:
            for index in range(20):
                await store.store(
                    MemoryItem(
                        agent_id="bench",
                        content=f"the quick brown fox retrieves memory number {index}",
                    )
                )
            hits = await store.search(MemoryQuery(agent_id="bench", limit=10))
            if not hits:
                raise RuntimeError("memory search returned no rows")
        finally:
            await store.close()

    async def _main() -> None:
        await _measure_async("store20+search", sample, opts, result.metrics)

    asyncio.run(_main())
    result.note = (
        "one trial = open :memory: store, initialize schema, store 20 items, "
        "search(agent_id, limit=10), close"
    )
    return result


def _target_sqlite(opts: Options) -> TargetResult:
    """GatewayStore open + a representative write/read on a temp database."""
    from agency.gateway.contract import EventKind, GatewayStore

    result = TargetResult("sqlite")

    def sample() -> None:
        with tempfile.TemporaryDirectory(prefix="agency-bench-sqlite-") as tmp:
            store = GatewayStore(os.path.join(tmp, "gateway.db"))
            try:
                request_id = "req-bench-1"
                store.admit_request(
                    request_id=request_id,
                    fingerprint="fingerprint-1",
                    owner_id="owner-1",
                    platform="local",
                    sender_id="sender-1",
                    conversation_id="conversation-1",
                    thread_id="thread-1",
                    destination_id="destination-1",
                )
                record = store.get_request(request_id)
                if record is None:
                    raise RuntimeError("admitted request was not readable")
                store.append_event(request_id, kind=EventKind.PROGRESS, text="bench")
                if not store.events_since(request_id):
                    raise RuntimeError("appended event was not readable")
            finally:
                store.close()

    _measure_sync("open+admit+event+read", sample, opts, result.metrics)
    result.note = (
        "one trial = open a fresh temp SQLite DB (schema init), admit_request, get_request, "
        "append_event, events_since, close, delete"
    )
    return result


def _target_serialization(opts: Options) -> TargetResult:
    """ForgeJobRequest model_dump_json + model_validate_json round-trip."""
    from agency.prototype.forge_api import ForgeJobRequest

    request = ForgeJobRequest(
        request_id="bench-0001",
        title="Benchmark request",
        task="x" * 4000,
        language="python",
        acceptance=[f"acceptance criterion {index}" for index in range(16)],
        test_paths=[f"tests/test_bench_{index}.py" for index in range(16)],
        scope="code",
        authorize_code=True,
    )
    result = TargetResult("serialization")

    def sample() -> None:
        payload = request.model_dump_json()
        again = ForgeJobRequest.model_validate_json(payload)
        if again.request_id != request.request_id:
            raise RuntimeError("round-trip lost the request id")

    _measure_sync("dump+validate", sample, opts, result.metrics)
    result.note = "one trial = ForgeJobRequest.model_dump_json + model_validate_json"
    return result


def _git_status() -> str:
    return subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


def _target_gui_build(opts: Options) -> TargetResult:
    """Time `npm --prefix gui run build` once and restore the tracked bundle."""
    npm = shutil.which("npm")
    if npm is None:
        raise TargetUnavailable("npm is not installed")
    bundle = ROOT / "src" / "agency" / "prototype" / "static" / "mission-control"
    dist = ROOT / "gui" / "dist"
    dist_existed = dist.exists()
    before = _git_status()
    result = TargetResult("gui-build")
    started = time.perf_counter()
    try:
        subprocess.run(
            [npm, "--prefix", "gui", "run", "build"],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=900,
            check=True,
        )
        result.metrics["build"] = [time.perf_counter() - started]
    finally:
        subprocess.run(
            ["git", "-C", str(ROOT), "checkout", "--", str(bundle.relative_to(ROOT))],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if not dist_existed and dist.exists():
            shutil.rmtree(dist, ignore_errors=True)
        after = _git_status()
        if after != before:
            result.note = f"WARNING: worktree changed by the build: {after!r}"
    result.note = (
        "single run (seconds-scale, no warmup); 'npm --prefix gui run build'; tracked "
        "mission-control bundle restored with git checkout afterwards"
        + (f"; {result.note}" if result.note else "")
    )
    return result


TARGETS: dict[str, Target] = {
    target.name: target
    for target in (
        Target(
            "cli-startup",
            "import agency.cli.main + typer assembly; agency --help",
            _target_cli_startup,
        ),
        Target(
            "butler-message",
            "ButlerService.handle_message_turn with a stub orchestrator",
            _target_butler_message,
        ),
        Target("dispatch", "orchestrator submit + wait on a trivial task", _target_dispatch),
        Target("tool-execution", "ToolDriver.run with fake LLM/registry", _target_tool_execution),
        Target(
            "memory-retrieval",
            "MemoryStore(:memory:) store + search round-trip",
            _target_memory_retrieval,
        ),
        Target("sqlite", "GatewayStore open + write/read on a temp DB", _target_sqlite),
        Target("serialization", "ForgeJobRequest dump_json + validate_json", _target_serialization),
        Target(
            "gui-build",
            "npm --prefix gui run build (restores the bundle)",
            _target_gui_build,
            opt_in=True,
        ),
    )
}


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def _print_report(results: list[TargetResult]) -> None:
    for result in results:
        print(f"== {result.name} ==")
        if result.status != "MEASURED":
            print(f"  NOT MEASURED: {result.reason}")
            continue
        for metric, samples in result.metrics.items():
            stats = _summary(samples)
            print(
                f"  {metric:<22} n={len(samples):<2} "
                f"median={stats['median_ms']:>9.2f} ms  "
                f"p95={stats['p95_ms']:>9.2f} ms  "
                f"min={stats['min_ms']:>9.2f} ms  "
                f"max={stats['max_ms']:>9.2f} ms"
            )
        if result.note:
            print(f"  note: {result.note}")
    measured = sum(1 for result in results if result.status == "MEASURED")
    print(f"\nbench: {measured}/{len(results)} target(s) measured")


def _as_json(results: list[TargetResult], opts: Options) -> dict[str, Any]:
    targets: dict[str, Any] = {}
    for result in results:
        entry: dict[str, Any] = {
            "status": result.status,
            "reason": result.reason,
            "note": result.note,
            "metrics": {},
        }
        for metric, samples in result.metrics.items():
            summary = _summary(samples)
            entry["metrics"][metric] = {
                "trials_s": samples,
                **summary,
            }
        targets[result.name] = entry
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "root": str(ROOT),
        "python": sys.version,
        "warmups": opts.warmups,
        "trials": opts.trials,
        "targets": targets,
    }


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bench.py",
        description="Performance baseline harness for The Agency (stdlib only).",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="TARGET",
        help="target to run (repeatable or comma-separated); default: every quick target",
    )
    parser.add_argument("--list", action="store_true", help="list the targets and exit")
    parser.add_argument("--warmups", type=int, default=2, help="warmup runs per metric (default 2)")
    parser.add_argument(
        "--trials", type=int, default=7, help="measured trials per metric (default 7)"
    )
    parser.add_argument("--json", metavar="PATH", help="write results as JSON ('-' for stdout)")
    parser.add_argument(
        "--verbose", action="store_true", help="keep target logs and print tracebacks"
    )
    return parser.parse_args(argv)


def _select_targets(namespace: argparse.Namespace) -> list[str]:
    selected: list[str] = []
    for chunk in namespace.only:
        for name in chunk.split(","):
            name = name.strip()
            if name and name not in selected:
                selected.append(name)
    for name in selected:
        if name not in TARGETS:
            print(f"bench: unknown target {name!r} (try --list)", file=sys.stderr)
            raise SystemExit(2)
    if not selected:
        selected = [name for name, target in TARGETS.items() if not target.opt_in]
    return selected


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if args.list:
        for name, target in TARGETS.items():
            suffix = "  [opt-in]" if target.opt_in else ""
            print(f"{name:<18} {target.description}{suffix}")
        return 0
    if args.trials < 1 or args.warmups < 0:
        print("bench: --trials must be >= 1 and --warmups >= 0", file=sys.stderr)
        return 2

    tmp_dir = _prepare_environment()
    try:
        _pin_source_tree()
        opts = Options(warmups=args.warmups, trials=args.trials, verbose=args.verbose)
        node = shutil.which("node")
        print("bench: The Agency performance baseline")
        print(f"  root:    {ROOT}")
        print(f"  python:  {sys.executable} ({sys.version.split()[0]})")
        print(f"  node:    {node or 'not found'}")
        print(
            f"  started: {time.strftime('%Y-%m-%d %H:%M:%S')}  warmups={opts.warmups} trials={opts.trials}"
        )
        selected = _select_targets(args)
        results: list[TargetResult] = []
        for name in selected:
            target = TARGETS[name]
            print(f"\n-- {name}: {target.description}")
            try:
                with _quiet(opts):
                    results.append(target.run(opts))
            except TargetUnavailable as exc:
                results.append(TargetResult(name, status="NOT MEASURED", reason=str(exc)))
            except Exception as exc:  # noqa: BLE001 - one target must not kill the run
                if args.verbose:
                    traceback.print_exc()
                results.append(
                    TargetResult(
                        name,
                        status="NOT MEASURED",
                        reason=f"{type(exc).__name__}: {exc}",
                    )
                )
        print()
        _print_report(results)
        if args.json:
            payload = json.dumps(_as_json(results, opts), indent=2)
            if args.json == "-":
                print(payload)
            else:
                Path(args.json).write_text(payload + "\n", encoding="utf-8")
                print(f"bench: JSON written to {args.json}")
        return 0 if all(result.status == "MEASURED" for result in results) else 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
