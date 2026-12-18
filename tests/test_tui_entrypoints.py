"""T00 behavior freeze for the two real TUI entry points.

Pins today's ``agency`` and ``forge`` console-script behavior (bare launch,
help, automation delegation, interactive flags, unknown commands, pipes) by
intercepting the TUI launchers. No Textual app is started, no file is written
and no service is invoked. Target behavior is recorded in the T00 table of
``docs/plans/2026-12-17-unified-agency-forge-tui.md``; breaking changes are
deliberate and are not applied here.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

FORGE_DELEGATED_COMMANDS = frozenset(
    {
        "adopt",
        "approvals",
        "approve",
        "audit-replay",
        "calibrate-export",
        "calibrate-score",
        "code",
        "critic",
        "decision-id",
        "deploy",
        "dispatch",
        "escalate",
        "health",
        "integrate",
        "jobs",
        "learn",
        "load",
        "maintenance",
        "mcp",
        "metrics",
        "pak-sync",
        "plan",
        "promote",
        "run",
        "schedule",
        "seed-metrics",
        "self-improve",
        "ship",
        "slo",
        "spec",
        "status",
        "submit",
        "tool",
        "tools",
        "trigger",
        "verify",
    }
)

TUI_EXPORTS = frozenset(
    {
        "AgencyApp",
        "BaseTUI",
        "Brain",
        "CheckResult",
        "ForgeApp",
        "Mode",
        "PermissionPolicy",
        "SpecDraft",
        "check_spec",
        "classify_system",
        "draft_from_text",
        "run_agency_tui",
        "run_forge_tui",
    }
)

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"


class FakeStdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@dataclass
class LauncherCalls:
    agency: list[dict[str, Any]] = field(default_factory=list)
    forge: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture(autouse=True)
def _isolated_yolo_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENCY_YOLO", raising=False)


@pytest.fixture
def launchers(monkeypatch: pytest.MonkeyPatch) -> LauncherCalls:
    import agency.tui.agency_app as agency_app_module
    import agency.tui.forge_app as forge_app_module

    calls = LauncherCalls()
    monkeypatch.setattr(
        agency_app_module, "run_agency_tui", lambda **kwargs: calls.agency.append(kwargs)
    )
    monkeypatch.setattr(
        forge_app_module, "run_forge_tui", lambda **kwargs: calls.forge.append(kwargs)
    )
    return calls


def _invoke(monkeypatch: pytest.MonkeyPatch, argv: list[str], *, tty: bool) -> None:
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "stdin", FakeStdin(tty))


def _run_agency(monkeypatch: pytest.MonkeyPatch, argv: list[str], *, tty: bool) -> None:
    from agency.cli.main import main

    _invoke(monkeypatch, argv, tty=tty)
    main()


def _run_forge(monkeypatch: pytest.MonkeyPatch, argv: list[str], *, tty: bool) -> None:
    from agency.forge.cli import main

    _invoke(monkeypatch, argv, tty=tty)
    main()


# --------------------------------------------------------------------------- #
# agency entry point
# --------------------------------------------------------------------------- #


def test_agency_bare_with_tty_opens_legacy_chat(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_agency(monkeypatch, ["agency"], tty=True)
    assert launchers.agency == [{"yolo": False}]
    assert launchers.forge == []


def test_agency_bare_in_a_pipe_prints_help_and_exits_2(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency"], tty=False)
    assert excinfo.value.code == 2
    assert launchers.agency == []


def test_agency_help_exits_zero(monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency", "--help"], tty=False)
    assert excinfo.value.code == 0
    assert launchers.agency == []


def test_agency_unknown_command_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency", "bogus"], tty=False)
    assert excinfo.value.code == 2
    assert launchers.agency == []


def test_agency_yolo_flag_is_stripped_before_launch(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_agency(monkeypatch, ["agency", "-yolo"], tty=True)
    assert launchers.agency == [{"yolo": True}]
    assert os.environ["AGENCY_YOLO"] == "1"


def test_agency_tui_forwards_model_and_server_url(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency", "tui", "--model", "m", "-u", "http://host:1"], tty=True)
    assert excinfo.value.code == 0
    assert launchers.agency == [{"yolo": False, "model": "m", "server_url": "http://host:1"}]


def test_agency_tui_yolo_option_bypasses_only_through_the_environment(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    # main() strips --yolo first, so the Typer option never sees it: the
    # launcher gets yolo=False and PermissionPolicy.from_env() reads AGENCY_YOLO.
    with pytest.raises(SystemExit):
        _run_agency(monkeypatch, ["agency", "tui", "--yolo"], tty=True)
    assert launchers.agency == [{"yolo": False, "model": None, "server_url": DEFAULT_SERVER_URL}]
    assert os.environ["AGENCY_YOLO"] == "1"


def test_agency_tui_ignores_piped_stdin(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    # An explicit TUI request is not gated on a TTY today.
    with pytest.raises(SystemExit):
        _run_agency(monkeypatch, ["agency", "tui"], tty=False)
    assert launchers.agency == [{"yolo": False, "model": None, "server_url": DEFAULT_SERVER_URL}]


# --------------------------------------------------------------------------- #
# forge entry point
# --------------------------------------------------------------------------- #


def test_forge_bare_starts_the_tui_even_in_a_pipe(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_forge(monkeypatch, ["forge"], tty=False)
    assert launchers.forge == [{"yolo": False, "model": None, "repo": "."}]


@pytest.mark.parametrize("flag", ["--help", "-h", "help"])
def test_forge_help_prints_text_without_starting_the_tui(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    _run_forge(monkeypatch, ["forge", flag], tty=False)
    assert "Forge TUI" in capsys.readouterr().out
    assert launchers.forge == []


def test_forge_model_and_repo_flags_start_the_tui(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_forge(monkeypatch, ["forge", "--model", "m", "--repo", "r"], tty=True)
    assert launchers.forge == [{"yolo": False, "model": "m", "repo": "r"}]


def test_forge_yolo_flag_starts_the_tui_audited(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_forge(monkeypatch, ["forge", "-yolo"], tty=True)
    assert launchers.forge == [{"yolo": True, "model": None, "repo": "."}]
    assert os.environ["AGENCY_YOLO"] == "1"


def test_forge_unknown_command_falls_into_chat_today(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    # Frozen as-is; the target contract turns this into an error, not chat.
    _run_forge(monkeypatch, ["forge", "bogus"], tty=True)
    assert launchers.forge == [{"yolo": False, "model": None, "repo": "."}]


def test_forge_flag_before_a_command_prevents_delegation(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls
) -> None:
    _run_forge(monkeypatch, ["forge", "--repo", "r", "status"], tty=True)
    assert launchers.forge == [{"yolo": False, "model": None, "repo": "r"}]


def test_forge_allowlist_matches_the_typer_registry() -> None:
    from agency.cli.main import forge_app

    registered = {command.name for command in forge_app.registered_commands}
    assert registered == FORGE_DELEGATED_COMMANDS
    assert len(FORGE_DELEGATED_COMMANDS) == 36


@pytest.mark.parametrize("command", sorted(FORGE_DELEGATED_COMMANDS))
def test_forge_delegates_each_command_to_the_agency_app(
    monkeypatch: pytest.MonkeyPatch, launchers: LauncherCalls, command: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_forge(monkeypatch, ["forge", command, "--help"], tty=True)
    assert excinfo.value.code == 0
    assert launchers.forge == []


# --------------------------------------------------------------------------- #
# exports and side effects
# --------------------------------------------------------------------------- #


def test_tui_package_exports_are_frozen() -> None:
    from agency import tui

    assert set(tui.__all__) == TUI_EXPORTS
    for name in TUI_EXPORTS:
        assert hasattr(tui, name)


def test_entrypoints_create_no_files(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    _run_agency(monkeypatch, ["agency"], tty=True)
    _run_forge(monkeypatch, ["forge"], tty=True)
    _run_forge(monkeypatch, ["forge", "--help"], tty=False)
    assert launchers.agency == [{"yolo": False}]
    assert len(launchers.forge) == 1
    assert list(tmp_path.iterdir()) == []
