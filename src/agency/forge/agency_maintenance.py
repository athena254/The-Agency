"""Focused Agency self-checks and isolated repair proposals."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from agency.system_knowledge import runtime_context

SUITES = {
    "core": ("test_agency_runtime", "test_orchestrator_specialist_dispatch"),
    "butler": ("test_butler_knowledge", "test_butler_fast_path"),
    "gateway": ("test_butler_gateway_http",),
    "agents": ("test_agents", "test_factory_coding_native"),
    "forge": ("test_forge_worker_command", "test_forge_pipeline", "test_forge_staged_build"),
}


def is_agency(root: Path) -> bool:
    return all(
        (root / marker).is_file()
        for marker in (
            "src/agency/orchestrator.py",
            "src/agency/butler/service.py",
            "src/agency/forge/external_agent.py",
            "pyproject.toml",
        )
    )


def worker_brief(root: Path, task: str) -> str:
    if not is_agency(root):
        return task
    return (
        f"{runtime_context()}\nYou are a Forge worker maintaining The Agency itself. "
        "Read agents.md, the relevant gaps.md entry and nearby tests first. "
        "Follow a request from gateway and Butler through orchestrator.py to agents, "
        "tools and evidence. Preserve owner, thread and memory isolation, authority "
        "checks, protected files, versioned prompt integrity and cancellation. "
        "Reproduce the defect, add a focused regression test and make the smallest fix. "
        "Use temporary stores. Never read secrets, contact users, start live services, "
        "edit running state, change approvals, commit, merge or deploy. "
        "Use python -m pytest on affected tests and Ruff on changed Python files. "
        "The local self-check is python -m agency.forge.agency_maintenance check. "
        "Do not run nested repairs. Report evidence and remaining risks.\n\n"
        f"Assignment: {task}"
    )


def suite_paths(area: str, changes: list[str]) -> list[str]:
    suites = {"core", area}
    paths = set()
    for change in changes:
        path = Path(change)
        if path.parts[:2] == ("src", "agency") and len(path.parts) > 2:
            suites.add(path.parts[2])
        if path.parent == Path("tests") and path.match("test_*.py"):
            paths.add(path.as_posix())
    for name in suites:
        paths.update(f"tests/{file}.py" for file in SUITES.get(name, ()))
    return sorted(paths)


def main() -> int:
    from agency.forge.pipeline import run_pipeline
    from agency.forge.test_runner import run_tests
    from agency.tui.forge_app import build_from_spec

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "build", "repair"))
    parser.add_argument("--area", choices=tuple(SUITES), default="core")
    parser.add_argument("--task")
    parser.add_argument("--expect-file", action="append", default=[])
    args = parser.parse_args()
    root = Path.cwd()
    if not is_agency(root):
        parser.error("Run from the root of The Agency repository")
    if args.action == "build":
        return subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", "recovered/wheels"],
            cwd=root,
            check=False,
            timeout=300,
        ).returncode
    if args.action == "check":
        paths = suite_paths(args.area, [])
        report = run_tests(root, paths, timeout_s=300, extra_args=["-q", "--tb=short"])
        print(
            json.dumps(
                {
                    "gate": report.gate,
                    "tests": paths,
                    "duration_s": report.duration_s,
                    "returncode": report.returncode,
                    "note": report.note,
                }
            )
        )
        if report.gate != "PASS":
            from agency.forge.gold_set import redact_secrets

            print(redact_secrets(report.stdout + "\n" + report.stderr)[-2400:], file=sys.stderr)
        return int(report.gate != "PASS")

    if not args.task or not args.task.strip() or not args.expect_file:
        parser.error("Repair requires --task and at least one --expect-file")
    if any(Path(p).anchor or ".." in Path(p).parts or not p.strip() for p in args.expect_file):
        parser.error("Expected files must be relative to the repository")

    def verify(worktree: str, changed: list[str], **kwargs: Any) -> Any:
        return run_pipeline(
            worktree,
            changed,
            test_paths=suite_paths(args.area, changed),
            test_timeout_s=300,
            **kwargs,
        )

    result = build_from_spec(
        root,
        args.task,
        staged=False,
        expected_files=tuple(args.expect_file),
        pipeline_runner=verify,
    )
    print(result.model_dump_json(indent=2))
    return int(result.gate != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
