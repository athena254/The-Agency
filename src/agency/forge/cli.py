"""Forge entry point: `forge` launches the Forge TUI.

Non-interactive subcommands delegate to the agency CLI's forge app:
`forge code <task>`, `forge tools`, `forge tool <name>`, `forge status`,
`forge ship` (gated local fast-forward; Tier6 salvage from 2dc83cb).
Use `-yolo` / `--yolo` to bypass human approvals (audited, session-only).
"""

from __future__ import annotations

import os
import sys


def _ensure_utf8_console() -> None:
    """Make console output UTF-8-safe under cp1252 (SG-4); never raise."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001,S110 - odd/redirected streams must not break the CLI
            pass


def _strip_yolo(argv: list[str]) -> tuple[bool, list[str]]:
    yolo = False
    rest: list[str] = []
    for arg in argv:
        if arg in ("-yolo", "--yolo"):
            yolo = True
        else:
            rest.append(arg)
    if yolo:
        os.environ["AGENCY_YOLO"] = "1"
    return yolo, rest


_DELEGATED_COMMANDS = (
    "plan",
    "spec",
    "adopt",
    "pak-sync",
    "pipeline",
    "build-tool",
    "shared-tools",
    "tune-tool",
    "maintenance",
    "trigger",
    "slo",
    "deploy",
    "decision-id",
    "audit-replay",
    "submit",
    "dispatch",
    "run",
    "jobs",
    "verify",
    "integrate",
    "learn",
    "critic",
    "escalate",
    "health",
    "schedule",
    "load",
    "promote",
    "approvals",
    "approve",
    "mcp",
    "code",
    "tools",
    "build-tool",
    "tune-tool",
    "shared-tools",
    "tool",
    "ship",
    "status",
    "self-improve",
    "seed-metrics",
    "metrics",
    "calibrate-export",
    "calibrate-score",
)


def main() -> None:
    _ensure_utf8_console()
    argv = sys.argv[1:]
    from agency.ui import launcher

    try:
        unified = launcher.unified_enabled()
    except launcher.LaunchConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    interactive = not argv or argv[0] not in (*_DELEGATED_COMMANDS, "--help", "-h", "help")
    if unified and interactive:
        # Parse interactive intent before legacy flag stripping: a rejected
        # flag never mutates AGENCY_YOLO.
        try:
            request = launcher.parse_launch_request(argv, workspace="forge")
            launcher.create_application(request).run()
        except launcher.LaunchConfigError as exc:
            print(f"configuration error: {exc}", file=sys.stderr)
            raise SystemExit(2) from None
        return
    yolo, argv = _strip_yolo(argv)
    if argv and argv[0] in _DELEGATED_COMMANDS:
        from agency.cli.main import _prefer_plain_output_when_piped
        from agency.cli.main import app as agency_app

        _prefer_plain_output_when_piped()
        agency_app(args=["forge", *argv])
        return
    if argv and argv[0] in ("--help", "-h", "help"):
        print(
            "forge — Forge TUI (full software factory)\n\nUsage: forge [-yolo] [--model M] [--repo PATH]\n       forge code <task> | forge tools | forge tool <name>\n       forge build-tool | tune-tool | shared-tools\n"
        )
        return
    model: str | None = None
    repo = "."
    i = 0
    while i < len(argv):
        if argv[i] in ("--model", "-m") and i + 1 < len(argv):
            model = argv[i + 1]
            i += 2
        elif argv[i] in ("--repo", "-r") and i + 1 < len(argv):
            repo = argv[i + 1]
            i += 2
        else:
            i += 1
    from agency.tui.forge_app import run_forge_tui

    run_forge_tui(yolo=yolo, model=model, repo=repo)


if __name__ == "__main__":
    main()
