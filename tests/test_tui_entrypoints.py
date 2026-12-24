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
        "build-tool",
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
        "pipeline",
        "build-tool",
        "shared-tools",
        "tune-tool",
        "plan",
        "promote",
        "run",
        "schedule",
        "seed-metrics",
        "self-improve",
        "shared-tools",
        "ship",
        "slo",
        "spec",
        "status",
        "submit",
        "tool",
        "tools",
        "trigger",
        "tune-tool",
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
        "safe_text",
        "UnifiedShell",
        "WORKSPACES",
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
    assert len(FORGE_DELEGATED_COMMANDS) == 40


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


# --------------------------------------------------------------------------- #
# T01 - one launch request, multiple entry points (switch default off)
# --------------------------------------------------------------------------- #


@dataclass
class UnifiedCalls:
    requests: list[Any] = field(default_factory=list)


@pytest.fixture
def unified(monkeypatch: pytest.MonkeyPatch) -> UnifiedCalls:
    from agency.ui import launcher

    calls = UnifiedCalls()

    class FakeApplication:
        def __init__(self, request: Any) -> None:
            self.request = request

        def run(self) -> None:
            calls.requests.append(self.request)

    monkeypatch.setattr(launcher, "create_application", FakeApplication)
    return calls


@pytest.fixture
def unified_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENCY_UNIFIED_TUI", "1")


def test_unified_switch_reads_only_zero_or_one() -> None:
    from agency.ui import launcher

    assert launcher.unified_enabled({}) is False
    assert launcher.unified_enabled({"AGENCY_UNIFIED_TUI": "0"}) is False
    assert launcher.unified_enabled({"AGENCY_UNIFIED_TUI": "1"}) is True
    with pytest.raises(launcher.LaunchConfigError):
        launcher.unified_enabled({"AGENCY_UNIFIED_TUI": "yes"})


def test_launch_request_validates_ids_and_never_carries_credentials() -> None:
    from agency.ui import launcher

    request = launcher.LaunchRequest(
        workspace="forge", profile="night-shift", job_target="job-42", server_url="http://h:1"
    )
    assert request.workspace == "forge"
    for bad in (
        {"profile": "has space"},
        {"job_target": "../../etc"},
        {"server_url": "http://user:secret@host:1"},
        {"server_url": "ftp://host"},
        {"workspace": "other"},  # type: ignore[arg-type]
    ):
        with pytest.raises(launcher.LaunchConfigError):
            launcher.LaunchRequest(**bad)


def test_agency_bare_with_switch_creates_one_agency_application(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    _run_agency(monkeypatch, ["agency"], tty=True)
    assert [(r.workspace, r.profile, r.job_target) for r in unified.requests] == [
        ("agency", "", "")
    ]
    assert launchers.agency == []


def test_agency_tui_with_switch_is_the_same_request_once(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    _run_agency(monkeypatch, ["agency", "tui", "-u", "http://host:1"], tty=True)
    assert len(unified.requests) == 1
    assert unified.requests[0].workspace == "agency"
    assert unified.requests[0].server_url == "http://host:1"
    assert launchers.agency == []


@pytest.mark.parametrize("flag", [["--yolo"], ["-yolo"], ["--model", "m"]])
def test_agency_tui_with_switch_rejects_legacy_flags_before_env_mutation(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
    flag: list[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency", "tui", *flag], tty=True)
    assert excinfo.value.code == 2
    assert "AGENCY_YOLO" not in os.environ
    assert launchers.agency == []
    assert unified.requests == []


def test_agency_bare_pipe_with_switch_still_prints_help_and_exits_2(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency"], tty=False)
    assert excinfo.value.code == 2
    assert launchers.agency == []
    assert unified.requests == []


def test_agency_help_with_switch_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency", "--help"], tty=False)
    assert excinfo.value.code == 0
    assert unified.requests == []


def test_forge_bare_with_switch_creates_one_forge_application(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    _run_forge(monkeypatch, ["forge"], tty=True)
    assert [r.workspace for r in unified.requests] == ["forge"]
    assert launchers.forge == []


def test_forge_delegated_command_still_delegates_with_switch(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_forge(monkeypatch, ["forge", "status", "--help"], tty=True)
    assert excinfo.value.code == 0
    assert unified.requests == []
    assert launchers.forge == []


def test_forge_yolo_with_switch_is_rejected_without_env_mutation(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    unified: UnifiedCalls,
    unified_on: None,
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _run_forge(monkeypatch, ["forge", "-yolo"], tty=True)
    assert excinfo.value.code == 2
    assert "AGENCY_YOLO" not in os.environ
    assert launchers.forge == []
    assert unified.requests == []


@pytest.mark.parametrize("entry", ["agency", "forge"])
def test_invalid_switch_value_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
    launchers: LauncherCalls,
    entry: str,
) -> None:
    monkeypatch.setenv("AGENCY_UNIFIED_TUI", "yes")
    run = _run_agency if entry == "agency" else _run_forge
    with pytest.raises(SystemExit) as excinfo:
        run(monkeypatch, [entry], tty=True)
    assert excinfo.value.code == 2
    assert launchers.agency == [] and launchers.forge == []
