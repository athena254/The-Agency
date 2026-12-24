"""Characterization: the top-level ``agency`` CLI surface.

Phase 1 safety net (see ``docs/refactor/CHARACTERIZATION_MAP.md``). Pins only
the coarse contract a refactor must not lose: ``--help`` succeeds and every
registered command group stays reachable, while misuse keeps exiting 2.
Subcommand behaviour is covered by the existing CLI tests.
"""

from typer.testing import CliRunner

from agency.cli.main import app

COMMAND_GROUPS = (
    "start",
    "stop",
    "status",
    "agent",
    "task",
    "memory",
    "evidence",
    "risk",
    "forge",
    "loop",
    "bridge",
    "governance",
    "capability",
)


def test_help_exits_zero_and_lists_every_command_group() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    missing = [group for group in COMMAND_GROUPS if group not in result.output]
    assert missing == []


def test_no_args_shows_help_and_exits_two() -> None:
    result = CliRunner().invoke(app, [])
    assert result.exit_code == 2
    assert "usage" in result.output.lower()


def test_unknown_command_exits_two() -> None:
    result = CliRunner().invoke(app, ["definitely-not-a-command"])
    assert result.exit_code == 2
