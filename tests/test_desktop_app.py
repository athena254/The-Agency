"""Hermetic contracts for the desktop supervisor; synthetic secrets only."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

from agency import desktop_app as app

SYNTHETIC_KEY = "synthetic-key-not-real-0123456789"
SYNTHETIC_TELEGRAM_TOKEN = "synthetic-telegram-token"
SYNTHETIC_TELEGRAM_USER_IDS = "111111, 222222"


# --------------------------------------------------------------------------- #
# Runtime-home / pilot-dir resolution
# --------------------------------------------------------------------------- #


def test_resolve_home_explicit_wins(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit"
    assert (
        app.resolve_home(explicit, environ={"AGENCY_APP_HOME": str(tmp_path / "env")}) == explicit
    )


def test_resolve_home_env_over_default(tmp_path: Path) -> None:
    env_home = tmp_path / "from-env"
    assert app.resolve_home(environ={"AGENCY_APP_HOME": str(env_home)}) == env_home


def test_resolve_home_frozen_uses_local_appdata(tmp_path: Path) -> None:
    local = tmp_path / "LocalAppData"
    assert app.resolve_home(environ={}, frozen=True, local_appdata=local) == local / "TheAgency"


def test_resolve_home_dev_repo_layout_when_env_present(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("AGENCY_LLM_API_KEY=x\n", encoding="utf-8")
    assert app.resolve_home(environ={}, frozen=False, repo_root=repo) == repo


def test_resolve_home_dev_falls_back_without_repo_layout(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    local = tmp_path / "LocalAppData"
    assert (
        app.resolve_home(environ={}, frozen=False, repo_root=repo, local_appdata=local)
        == local / "TheAgency"
    )


def test_resolve_pilot_dir_dev_repo_mode_stays_out_of_checkout(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    local = tmp_path / "LocalAppData"
    pilot = app.resolve_pilot_dir(
        repo, environ={}, frozen=False, repo_root=repo, local_appdata=local
    )
    assert pilot == (local / "TheAgency" / "pilot").resolve()
    assert not pilot.is_relative_to(repo.resolve())


def test_resolve_pilot_dir_explicit_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert app.resolve_pilot_dir(home, environ={}, frozen=True) == (home / "pilot").resolve()
    assert (
        app.resolve_pilot_dir(home, tmp_path / "elsewhere", environ={}, frozen=True)
        == (tmp_path / "elsewhere").resolve()
    )


# --------------------------------------------------------------------------- #
# .env template creation (no secrets, never overwrites)
# --------------------------------------------------------------------------- #


def test_ensure_env_file_creates_ember_preset_without_key_material(
    tmp_path: Path,
) -> None:
    path, created = app.ensure_env_file(tmp_path)
    assert created
    text = path.read_text(encoding="utf-8")
    assert "AGENCY_LLM_PROVIDER=openai" in text
    assert "AGENCY_LLM_BASE_URL=https://ai-gateway.vercel.sh/v1" in text
    assert "AGENCY_LLM_MODEL=meta/muse-ember-1.1" in text
    assert "2026-12-15" in text
    # Empty key line only: no key material anywhere in the template.
    assert "AGENCY_LLM_API_KEY=\n" in text
    assert "sk-" not in text
    assert SYNTHETIC_KEY not in text


def test_ensure_env_file_never_overwrites_existing(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    original = f"AGENCY_LLM_API_KEY={SYNTHETIC_KEY}\n"
    path.write_text(original, encoding="utf-8")
    returned, created = app.ensure_env_file(tmp_path)
    assert returned == path
    assert not created
    assert path.read_text(encoding="utf-8") == original


def test_set_env_value_replaces_empty_key_line(tmp_path: Path) -> None:
    path, _ = app.ensure_env_file(tmp_path)
    app.set_env_value(path, "AGENCY_LLM_API_KEY", SYNTHETIC_KEY)
    values = app.parse_env_file(path)
    assert values["AGENCY_LLM_API_KEY"] == SYNTHETIC_KEY
    # Preset lines survive intact.
    assert values["AGENCY_LLM_MODEL"] == "meta/muse-ember-1.1"


# --------------------------------------------------------------------------- #
# Pilot config generation from env (redacted output carries no key)
# --------------------------------------------------------------------------- #


def test_build_pilot_config_from_env_values() -> None:
    config = app.build_pilot_config(
        {
            "AGENCY_LLM_MODEL": "meta/muse-ember-1.1",
            "AGENCY_LLM_BASE_URL": "https://ai-gateway.vercel.sh/v1",
            "AGENCY_LLM_API_KEY": SYNTHETIC_KEY,
        }
    )
    assert config["provider"] == "openai"
    assert config["model"] == "meta/muse-ember-1.1"
    assert config["base_url"] == "https://ai-gateway.vercel.sh/v1"
    assert config["api_key"] == SYNTHETIC_KEY
    assert config["temperature"] == 0.2
    assert config["timeout"] == 30.0
    assert config["owner_id"]
    assert config["subject_id"]


def test_build_pilot_config_defaults_to_ember_preset() -> None:
    config = app.build_pilot_config({})
    assert config["model"] == "meta/muse-ember-1.1"
    assert config["base_url"] == "https://ai-gateway.vercel.sh/v1"
    assert config["api_key"] == ""


def test_redacted_pilot_config_hides_key() -> None:
    config = app.build_pilot_config({"AGENCY_LLM_API_KEY": SYNTHETIC_KEY})
    rendered = str(app.redact_pilot_config(config))
    assert SYNTHETIC_KEY not in rendered
    assert "***" in rendered


def test_write_pilot_config_round_trips_inside_pilot_dir(tmp_path: Path) -> None:
    pilot_dir = tmp_path / "pilot"
    path = app.write_pilot_config(
        pilot_dir, app.build_pilot_config({"AGENCY_LLM_API_KEY": SYNTHETIC_KEY})
    )
    assert path.parent == pilot_dir
    assert app.parse_env_file(path) == {}  # JSON, not env format; no crash
    assert SYNTHETIC_KEY in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Ports
# --------------------------------------------------------------------------- #


def test_resolve_ports_defaults_and_overrides() -> None:
    assert app.resolve_ports({}) == {"api": 8000, "butler": 8001, "pilot": 47110}
    assert app.resolve_ports({"AGENCY_API_PORT": "9100"})["api"] == 9100
    assert app.resolve_ports({"AGENCY_API_PORT": "9100"}, api=9200)["api"] == 9200
    with pytest.raises(ValueError):
        app.resolve_ports({}, api=70000)


def test_find_busy_ports_detects_bound_socket() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((app.HOST, 0))
        port = sock.getsockname()[1]
        assert app.find_busy_ports([port]) == [port]
    assert app.find_busy_ports([port]) == []


# --------------------------------------------------------------------------- #
# API tokens provisioning (shape only; secret values never printed/asserted)
# --------------------------------------------------------------------------- #

_SENTINEL_TOKEN = "sentinel-token-not-real-0123456789"


def _write_token_file(path: Path, token: str = _SENTINEL_TOKEN) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps([{"token": token, "caller_id": "sentinel", "role": "owner"}])
    path.write_text(original, encoding="utf-8")
    return original


def test_ensure_api_tokens_creates_owner_file_in_nonrepo_home(tmp_path: Path) -> None:
    home = tmp_path / "AppData" / "TheAgency"
    logs: list[str] = []
    result = app.ensure_api_tokens(
        home, {}, frozen=False, repo_root=tmp_path / "repo", log=logs.append
    )
    assert result is not None
    path = Path(result)
    assert path == home / "api-tokens.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 1
    entry = data[0]
    assert set(entry) == {"token", "caller_id", "role"}
    assert entry["caller_id"] == "danny"
    assert entry["role"] == "owner"
    assert isinstance(entry["token"], str) and len(entry["token"]) >= 24
    # Logged path + phrase only; the generated value appears nowhere.
    rendered_logs = "\n".join(logs)
    assert str(path) in rendered_logs
    assert "created owner token file" in rendered_logs
    assert entry["token"] not in rendered_logs


def test_ensure_api_tokens_frozen_creates_even_at_repo_shaped_home(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    result = app.ensure_api_tokens(home, {}, frozen=True, repo_root=home)
    assert result is not None
    assert (home / "api-tokens.json").is_file()


def test_ensure_api_tokens_never_overwrites_existing_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    token_path = home / "api-tokens.json"
    original = _write_token_file(token_path)
    result = app.ensure_api_tokens(home, {}, frozen=True)
    assert result == str(token_path)
    assert token_path.read_text(encoding="utf-8") == original


def test_ensure_api_tokens_preset_env_wins_and_creates_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    preset = tmp_path / "operator-tokens.json"
    result = app.ensure_api_tokens(home, {"AGENCY_API_TOKENS": str(preset)}, frozen=True)
    assert result == str(preset)
    assert not (home / "api-tokens.json").exists()


def test_ensure_api_tokens_dev_repo_mode_never_creates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    result = app.ensure_api_tokens(repo, {}, frozen=False, repo_root=repo)
    assert result is None
    assert not (repo / "api-tokens.json").exists()


def test_ensure_api_tokens_dev_repo_mode_honours_existing_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    token_path = repo / "api-tokens.json"
    original = _write_token_file(token_path)
    result = app.ensure_api_tokens(repo, {}, frozen=False, repo_root=repo)
    assert result == str(token_path)
    assert token_path.read_text(encoding="utf-8") == original


def test_child_env_tokens_for_api_butler_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENCY_API_TOKENS", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    home = tmp_path / "home"
    token_path = home / "api-tokens.json"
    _write_token_file(token_path)
    ports = {"api": 8000, "butler": 8001, "pilot": 47110}
    for service in ("api", "butler"):
        env = app._child_env(home, {}, ports, frozen=True, repo=tmp_path, service=service)
        assert env["AGENCY_API_TOKENS"] == str(token_path)
    for service in ("pilot", "telegram"):
        env = app._child_env(home, {}, ports, frozen=True, repo=tmp_path, service=service)
        assert "AGENCY_API_TOKENS" not in env


def test_child_env_tokens_preset_passthrough_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preset = str(tmp_path / "operator-tokens.json")
    monkeypatch.setenv("AGENCY_API_TOKENS", preset)
    ports = {"api": 8000, "butler": 8001, "pilot": 47110}
    env = app._child_env(
        tmp_path / "home",
        {},
        ports,
        frozen=True,
        repo=tmp_path,
        service="api",
        api_tokens=preset,
    )
    assert env["AGENCY_API_TOKENS"] == preset
    pilot_env = app._child_env(
        tmp_path / "home",
        {},
        ports,
        frozen=True,
        repo=tmp_path,
        service="pilot",
        api_tokens=preset,
    )
    assert "AGENCY_API_TOKENS" not in pilot_env


def test_child_env_telegram_token_only_for_telegram_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_IDS", raising=False)
    ports = {"api": 8000, "butler": 8001, "pilot": 47110}
    values = {
        "TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN,
        "TELEGRAM_ALLOWED_USER_IDS": SYNTHETIC_TELEGRAM_USER_IDS,
    }
    telegram_env = app._child_env(
        tmp_path / "home",
        values,
        ports,
        frozen=True,
        repo=tmp_path,
        service="telegram",
    )
    assert telegram_env["TELEGRAM_BOT_TOKEN"] == SYNTHETIC_TELEGRAM_TOKEN
    assert telegram_env["TELEGRAM_ALLOWED_USER_IDS"] == SYNTHETIC_TELEGRAM_USER_IDS
    for service in ("api", "butler", "pilot"):
        env = app._child_env(
            tmp_path / "home",
            values,
            ports,
            frozen=True,
            repo=tmp_path,
            service=service,
        )
        assert "TELEGRAM_BOT_TOKEN" not in env
        assert "TELEGRAM_ALLOWED_USER_IDS" not in env


def test_env_template_mentions_packaged_api_tokens_and_telegram_opt_in(
    tmp_path: Path,
) -> None:
    path, _ = app.ensure_env_file(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert "#AGENCY_API_TOKENS=" in text
    assert "api-tokens.json" in text
    assert "#TELEGRAM_BOT_TOKEN=" in text
    assert "#TELEGRAM_ALLOWED_USER_IDS=" in text
    # Commented lines only: nothing is set from the template.
    values = app.parse_env_file(path)
    assert "AGENCY_API_TOKENS" not in values
    assert "TELEGRAM_BOT_TOKEN" not in values
    assert "TELEGRAM_ALLOWED_USER_IDS" not in values


# --------------------------------------------------------------------------- #
# Telegram supervision (opt-in): flag semantics, fail-fast, child spec
# --------------------------------------------------------------------------- #


def test_resolve_telegram_service_default_off() -> None:
    assert app.resolve_telegram_service(False, {}) is False
    assert app.resolve_telegram_service(False, {"AGENCY_TELEGRAM_SERVICE": "0"}) is False
    assert app.resolve_telegram_service(False, {"AGENCY_TELEGRAM_SERVICE": "off"}) is False
    assert app.resolve_telegram_service(True, {}) is True
    for raw in ("1", "true", "TRUE", "yes", "on"):
        assert app.resolve_telegram_service(False, {"AGENCY_TELEGRAM_SERVICE": raw}) is True


def test_telegram_preflight_ok_with_token_and_allowlist() -> None:
    for raw_ids in ("111111", "111111,222222", "111111, 222222", "111111 222222"):
        values = {
            "TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN,
            "TELEGRAM_ALLOWED_USER_IDS": raw_ids,
        }
        assert app.telegram_preflight_error(values, enabled=True) is None


def test_telegram_preflight_never_fires_when_disabled() -> None:
    for values in (
        {},
        {"TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN},
        {"TELEGRAM_ALLOWED_USER_IDS": "not-a-number"},
        {
            "TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN,
            "TELEGRAM_ALLOWED_USER_IDS": "not-a-number",
        },
    ):
        assert app.telegram_preflight_error(values, enabled=False) is None


def test_telegram_preflight_token_only_fails_naming_allowlist() -> None:
    # A token with an empty allowlist is an OPEN bot at library level; the
    # supervisor must refuse it before any spawn.
    for values in (
        {"TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN},
        {"TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN, "TELEGRAM_ALLOWED_USER_IDS": ""},
        {"TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN, "TELEGRAM_ALLOWED_USER_IDS": "   "},
        {"TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN, "TELEGRAM_ALLOWED_USER_IDS": " , "},
    ):
        error = app.telegram_preflight_error(values, enabled=True)
        assert error is not None
        assert "TELEGRAM_ALLOWED_USER_IDS" in error
        assert SYNTHETIC_TELEGRAM_TOKEN not in error


def test_telegram_preflight_allowlist_only_fails_naming_token() -> None:
    for values in (
        {"TELEGRAM_ALLOWED_USER_IDS": SYNTHETIC_TELEGRAM_USER_IDS},
        {},
        {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_ALLOWED_USER_IDS": SYNTHETIC_TELEGRAM_USER_IDS},
        {"TELEGRAM_BOT_TOKEN": "   ", "TELEGRAM_ALLOWED_USER_IDS": SYNTHETIC_TELEGRAM_USER_IDS},
    ):
        error = app.telegram_preflight_error(values, enabled=True)
        assert error is not None
        assert "TELEGRAM_BOT_TOKEN" in error


@pytest.mark.parametrize("raw_ids", ["notanumber", "111111,abc", "111111 -222222", "0"])
def test_telegram_preflight_malformed_allowlist_fails(raw_ids: str) -> None:
    values = {
        "TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN,
        "TELEGRAM_ALLOWED_USER_IDS": raw_ids,
    }
    error = app.telegram_preflight_error(values, enabled=True)
    assert error is not None
    assert "TELEGRAM_ALLOWED_USER_IDS" in error
    # The offending value is never echoed back.
    assert raw_ids not in error
    assert SYNTHETIC_TELEGRAM_TOKEN not in error


def test_telegram_child_command_frozen_and_dev() -> None:
    assert app._serve_command(True, "telegram") == [sys.executable, "--serve", "telegram"]
    assert app._serve_command(False, "telegram") == [
        sys.executable,
        "-m",
        "telegram_bot",
    ]


def test_serve_target_telegram_dispatches_module_without_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_run_module(name: str, run_name: str | None = None) -> None:
        calls.append((name, run_name or ""))

    monkeypatch.setattr(app.runpy, "run_module", fake_run_module)
    assert app._serve_target(["telegram"]) == 0
    assert calls == [("telegram_bot", "__main__")]


def test_serve_target_http_targets_still_require_port() -> None:
    assert app._serve_target(["api"]) == 2


def test_run_supervisor_telegram_flag_fails_fast_without_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"

    def fake_read_env_values(_home: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
        return {"AGENCY_LLM_API_KEY": SYNTHETIC_KEY}

    monkeypatch.setattr(app, "read_env_values", fake_read_env_values)
    monkeypatch.delenv("AGENCY_TELEGRAM_SERVICE", raising=False)

    def forbidden_popen(*args: object, **kwargs: object) -> object:
        raise AssertionError("supervisor attempted to spawn a child")

    monkeypatch.setattr(app.subprocess, "Popen", forbidden_popen)
    code = app.run_supervisor(
        [
            "--home",
            str(home),
            "--no-prompt",
            "--no-browser",
            "--telegram-service",
        ]
    )
    assert code == 2
    # Fail-fast happens before any spawn: no pid files were written.
    pids = home / "pids"
    assert not pids.exists() or not list(pids.glob("*.pid"))


def test_run_supervisor_telegram_flag_fails_fast_without_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"

    def fake_read_env_values(_home: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
        return {
            "AGENCY_LLM_API_KEY": SYNTHETIC_KEY,
            "TELEGRAM_BOT_TOKEN": SYNTHETIC_TELEGRAM_TOKEN,
        }

    monkeypatch.setattr(app, "read_env_values", fake_read_env_values)
    monkeypatch.delenv("AGENCY_TELEGRAM_SERVICE", raising=False)

    def forbidden_popen(*args: object, **kwargs: object) -> object:
        raise AssertionError("supervisor attempted to spawn a child")

    monkeypatch.setattr(app.subprocess, "Popen", forbidden_popen)
    code = app.run_supervisor(
        [
            "--home",
            str(home),
            "--no-prompt",
            "--no-browser",
            "--telegram-service",
        ]
    )
    assert code == 2
    # Fail-fast happens before any spawn: no pid files were written.
    pids = home / "pids"
    assert not pids.exists() or not list(pids.glob("*.pid"))
