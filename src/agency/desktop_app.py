"""Single-entry desktop supervisor for The Agency (``Agency.exe``).

One process supervises the three product services as a single app:

* API     -- ``agency.api.server:app``        (:8000,  ``GET /v1/health``)
* Butler  -- ``agency.butler.server:app``     (:8001,  ``GET /v1/health``)
* Pilot   -- ``agency.prototype.pilot_launcher`` (:47110) -- serves the pilot
  UI at ``/pilot`` and Mission Control at ``/mission-control`` (see
  ``agency.prototype.app.create_app``). The prototype e2e fixture
  (:8300, ``agency.prototype.e2e_app``) is a *test* fixture and is
  deliberately NOT supervised.

Stdlib only at import time: this module is the frozen re-exec entry point,
and the pilot target must import ``agency.prototype.pilot_launcher`` before
any other ``agency.*`` module (it disables dotenv loading first).

Runtime-home resolution (where ``.env``, databases, pilot state, logs and
pid files live -- the install dir under ``Program Files`` is not writable):

1. ``--home`` flag, then ``AGENCY_APP_HOME`` env var.
2. Frozen builds: ``%LOCALAPPDATA%\\TheAgency``.
3. Development (not frozen): if the repo layout is present (repo ``.env``
   or ``data/``), the repo root is used so developers keep their existing
   ``.env``/databases; otherwise ``%LOCALAPPDATA%\\TheAgency``.

The pilot data dir is separate by necessity: ``pilot_launcher`` refuses any
data dir inside the installation/repo tree. It resolves as
``--pilot-data-dir`` > ``AGENCY_PILOT_DATA_DIR`` > ``<home>/pilot`` -- except
in dev repo-layout mode, where it defaults to
``%LOCALAPPDATA%\\TheAgency\\pilot`` so the repo checkout stays untouched by
pilot state (``owner.token``, pilot databases, ``config.json``).

First run creates ``<home>/.env`` from :data:`ENV_TEMPLATE` (no secrets are
ever baked into the app or installer). If no API key is configured and stdin
is a TTY, the supervisor prompts for one (hidden input, written only to the
local ``.env``); otherwise it fails fast with instructions -- the pilot
launcher rejects an empty key, so there is no point spawning doomed children.

API bearer tokens (``AGENCY_API_TOKENS`` -> JSON token file for the API/Butler
children only; pilot has its own ``owner.token`` flow and never gets it):
preset (parent env / runtime ``.env``) wins unchanged, else an existing
``<home>/api-tokens.json`` is used, else the supervisor creates a single
owner entry there. Creation happens only in frozen/packaged mode or when
``<home>`` is not the repo root (AppData-like homes); dev repo-layout mode
(``<home>`` == repo root, not frozen) never creates it, so a checkout stays
secret-free -- a preset or an already-existing file is still honoured.
The generated token value is never printed or logged (path only).

Telegram bot supervision is OPTIONAL and off by default:
``--telegram-service`` or ``AGENCY_TELEGRAM_SERVICE=1``. When on, it requires
BOTH ``TELEGRAM_BOT_TOKEN`` and a non-empty, well-formed
``TELEGRAM_ALLOWED_USER_IDS`` in the runtime env/``.env`` (presence/shape
checked only, values never logged) and fails fast before any service is
spawned without either. The allowlist requirement is load-bearing: the
telegram handler treats an empty library-level allowlist as allow-all, and
the supervisor spawns the ``telegram_bot`` module directly, bypassing the
canonical launcher's separate fail-fast check -- a token-only packaged bot
would otherwise run open to every Telegram user.
The bot (``telegram_bot`` poller) is spawned last, after pilot health, and
gated on staying alive ~2s since it has no HTTP health surface; afterwards
it is monitored and shut down exactly like the other children.

Stop with Ctrl+C / SIGTERM (console builds). On Windows the children are
placed in a Job Object with ``KILL_ON_JOB_CLOSE`` so they cannot outlive a
killed supervisor; pid files under ``<home>/pids/`` name them either way.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import runpy
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

__all__ = [
    "API_TOKENS_ENV_VAR",
    "API_TOKENS_FILENAME",
    "ENV_TEMPLATE",
    "TELEGRAM_ALLOWED_ENV_VAR",
    "TELEGRAM_ENV_VAR",
    "TELEGRAM_SERVICE_ENV_VAR",
    "build_pilot_config",
    "ensure_api_tokens",
    "ensure_env_file",
    "find_busy_ports",
    "main",
    "parse_env_file",
    "read_env_values",
    "redact_pilot_config",
    "resolve_home",
    "resolve_pilot_dir",
    "resolve_ports",
    "resolve_telegram_service",
    "set_env_value",
    "telegram_preflight_error",
    "write_pilot_config",
]

HOST = "127.0.0.1"
HOME_DIR_NAME = "TheAgency"
PILOT_CONFIG_NAME = "config.json"
PRESET_PROVIDER = "openai"
PRESET_BASE_URL = "https://ai-gateway.vercel.sh/v1"
PRESET_MODEL = "meta/muse-ember-1.1"
DEFAULT_OWNER_ID = "owner"
DEFAULT_SUBJECT_ID = "local-owner"
API_TOKENS_ENV_VAR = "AGENCY_API_TOKENS"
API_TOKENS_FILENAME = "api-tokens.json"
TELEGRAM_ENV_VAR = "TELEGRAM_BOT_TOKEN"
TELEGRAM_ALLOWED_ENV_VAR = "TELEGRAM_ALLOWED_USER_IDS"
TELEGRAM_SERVICE_ENV_VAR = "AGENCY_TELEGRAM_SERVICE"
_TELEGRAM_STARTUP_ALIVE_S = 2.0
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})

#: Written to ``<home>/.env`` on first run. Contains NO secret material:
#: the API key line is intentionally empty and filled in on first run.
ENV_TEMPLATE = """\
# ============================================================================
# The Agency -- local configuration (created on first run).
# Edit this file on THIS machine only. Never commit it or share its key.
# ============================================================================

# --- LLM (pilot + API/Butler routing) ---------------------------------------
# Preset: Vercel AI Gateway, OpenAI-compatible endpoint.
# NOTE (time limit): meta/muse-ember-1.1 via this preset is free until
# 2026-12-15; after that date Vercel bills requests (or stops serving them
# if billing is not enabled). Change provider/model/base URL below anytime.
AGENCY_LLM_PROVIDER=openai
AGENCY_LLM_BASE_URL=https://ai-gateway.vercel.sh/v1
AGENCY_LLM_MODEL=meta/muse-ember-1.1
# Paste your Vercel AI Gateway API key after '=' (first run may prompt you).
# The pilot refuses to start while this is empty.
AGENCY_LLM_API_KEY=

# --- Butler gateway ----------------------------------------------------------
# "none" = keyword routing only (no key needed). To enable LLM routing set
# BUTLER_LLM_PROVIDER=openai and BUTLER_LLM_MODEL=meta/muse-ember-1.1.
BUTLER_LLM_PROVIDER=none
BUTLER_LLM_MODEL=
BUTLER_LLM_BASE_URL=
BUTLER_API_KEY_ENV_VAR=AGENCY_LLM_API_KEY
BUTLER_DECISION_PROVIDER=none

# --- API bearer tokens (API/Butler authed routes) ----------------------------
# Packaged installs auto-create <home>/api-tokens.json (single owner entry,
# ACL-restricted; its value is never printed) on first run and pass its path
# to API/Butler as AGENCY_API_TOKENS. Progress past the 503
# "Peer authorization is unavailable" needs that file (or your own, below).
# To use an operator-managed token file instead, uncomment and set its path
# (the supervisor then passes it through unchanged and never overwrites it):
#AGENCY_API_TOKENS=

# --- Telegram bot (optional, OFF by default) -----------------------------------
# Only used with --telegram-service / AGENCY_TELEGRAM_SERVICE=1. The
# supervisor refuses to start that mode without BOTH a token and a
# comma/space-separated list of numeric allowed user IDs below -- an empty
# allowlist would make the bot reachable by anyone.
#TELEGRAM_BOT_TOKEN=
#TELEGRAM_ALLOWED_USER_IDS=

# --- Supervisor ports (override for testing; requires a restart) -------------
AGENCY_API_PORT=8000
AGENCY_BUTLER_PORT=8001
AGENCY_PILOT_PORT=47110

# --- Logging ------------------------------------------------------------------
AGENCY_LOG_LEVEL=INFO
"""

_DEFAULT_PORTS: dict[str, int] = {"api": 8000, "butler": 8001, "pilot": 47110}
_PORT_ENV_VARS: dict[str, str] = {
    "api": "AGENCY_API_PORT",
    "butler": "AGENCY_BUTLER_PORT",
    "pilot": "AGENCY_PILOT_PORT",
}
_DATA_FILES: tuple[tuple[str, str], ...] = (
    ("AGENCY_TASKS_DB", "tasks.db"),
    ("AGENCY_AUDIT_DB", "audit.db"),
    ("AGENCY_EVIDENCE_DB", "evidence.db"),
    ("AGENCY_MEMORY_DB", "memory.db"),
    ("AGENCY_PROMPTS_DB", "prompts.db"),
    ("AGENCY_SKILL_DB_PATH", "skills.db"),
    ("AGENCY_FACTORY_DB", "factory.db"),
    ("AGENCY_ATTESTATION_DB", "attestations.db"),
)
_PROPAGATED_ENV_KEYS: tuple[str, ...] = (
    "AGENCY_LLM_PROVIDER",
    "AGENCY_LLM_MODEL",
    "AGENCY_LLM_BASE_URL",
    "AGENCY_LLM_API_KEY",
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
)
#: Only ever set on the telegram child (least privilege: no other child
#: needs the bot token, and the bot does not need the LLM keys via this path).
_TELEGRAM_ENV_KEYS: tuple[str, ...] = (
    TELEGRAM_ENV_VAR,
    TELEGRAM_ALLOWED_ENV_VAR,
)


# --------------------------------------------------------------------------- #
# Path resolution (pure; injectable for tests)
# --------------------------------------------------------------------------- #


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _default_local_appdata(env: Mapping[str, str]) -> Path:
    configured = env.get("LOCALAPPDATA")
    if configured:
        return Path(configured)
    if sys.platform == "win32":
        return Path.home() / "AppData" / "Local"
    return Path.home() / ".local" / "share"


def _default_repo_root() -> Path:
    # src/agency/desktop_app.py -> parents: [agency, src, repo]
    return Path(__file__).resolve().parents[2]


def _resolve(
    explicit: str | Path | None,
    env: Mapping[str, str],
    *,
    frozen: bool,
    repo: Path | None,
    local_appdata: Path,
) -> Path:
    if explicit:
        return Path(explicit)
    from_env = env.get("AGENCY_APP_HOME")
    if from_env:
        return Path(from_env)
    if frozen:
        return local_appdata / HOME_DIR_NAME
    if repo is not None and ((repo / ".env").is_file() or (repo / "data").is_dir()):
        return repo
    return local_appdata / HOME_DIR_NAME


def resolve_home(
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    frozen: bool | None = None,
    repo_root: Path | None = None,
    local_appdata: Path | None = None,
) -> Path:
    """Resolve the runtime home (see module docstring for the rules)."""
    env = dict(os.environ) if environ is None else environ
    is_frozen = _is_frozen() if frozen is None else frozen
    repo = repo_root
    if repo is None and not is_frozen:
        repo = _default_repo_root()
    if is_frozen:
        repo = None
    local = _default_local_appdata(env) if local_appdata is None else local_appdata
    return _resolve(explicit, env, frozen=is_frozen, repo=repo, local_appdata=local)


def resolve_pilot_dir(
    home: Path,
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    frozen: bool | None = None,
    repo_root: Path | None = None,
    local_appdata: Path | None = None,
) -> Path:
    """Resolve the isolated pilot data dir (never inside the repo/install)."""
    env = dict(os.environ) if environ is None else environ
    if explicit:
        return Path(explicit).resolve()
    from_env = env.get("AGENCY_PILOT_DATA_DIR")
    if from_env:
        return Path(from_env).resolve()
    is_frozen = _is_frozen() if frozen is None else frozen
    repo = _default_repo_root() if repo_root is None and not is_frozen else repo_root
    if not is_frozen and repo is not None and home.resolve() == repo.resolve():
        # Dev repo-layout mode: pilot state must stay out of the checkout.
        local = _default_local_appdata(env) if local_appdata is None else local_appdata
        return (local / HOME_DIR_NAME / "pilot").resolve()
    return (home / "pilot").resolve()


def resolve_ports(
    environ: Mapping[str, str] | None = None,
    *,
    api: int | None = None,
    butler: int | None = None,
    pilot: int | None = None,
) -> dict[str, int]:
    """Resolve service ports: flag > env > default (8000/8001/47110)."""
    env = dict(os.environ) if environ is None else environ
    flags = {"api": api, "butler": butler, "pilot": pilot}
    ports: dict[str, int] = {}
    for name, env_var in _PORT_ENV_VARS.items():
        raw = flags[name] if flags[name] is not None else env.get(env_var)
        port = int(raw) if raw is not None else _DEFAULT_PORTS[name]
        if not 1 <= port <= 65535:
            raise ValueError(f"invalid port for {name}: {port}")
        ports[name] = port
    return ports


def find_busy_ports(ports: Iterable[int], host: str = HOST) -> list[int]:
    """Return the subset of ``ports`` that cannot be bound on ``host``."""
    busy: list[int] = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, int(port)))
            except OSError:
                busy.append(int(port))
    return busy


# --------------------------------------------------------------------------- #
# .env handling (template creation, parsing, key prompt persistence)
# --------------------------------------------------------------------------- #


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a simple ``KEY=value`` env file (comments/quotes tolerated)."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            values[key] = value
    return values


def read_env_values(home: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Merged config values: ``<home>/.env`` first, real environment wins."""
    values = parse_env_file(home / ".env")
    values.update(dict(os.environ) if environ is None else environ)
    return values


def ensure_env_file(home: Path) -> tuple[Path, bool]:
    """Create ``<home>/.env`` from the template iff missing. Returns (path, created)."""
    env_path = home / ".env"
    if env_path.is_file():
        return env_path, False
    home.mkdir(parents=True, exist_ok=True)
    env_path.write_text(ENV_TEMPLATE, encoding="utf-8")
    return env_path, True


def set_env_value(path: Path, key: str, value: str) -> None:
    """Set ``key=value`` in an env file in place (append if absent)."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    prefix = f"{key}="
    replaced = False
    out: list[str] = []
    for line in lines:
        if not replaced and line.lstrip().startswith(prefix):
            out.append(f"{key}={value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _first(values: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = values.get(name)
        if value:
            return value
    return ""


def _key_shape_ok(key: str) -> bool:
    """Pilot requires a non-empty printable-ASCII credential (no spaces)."""
    return bool(key) and all(33 <= ord(char) <= 126 for char in key)


def build_pilot_config(values: Mapping[str, str]) -> dict[str, object]:
    """Build the pilot ``config.json`` payload from merged env values.

    The pilot launcher accepts only the ``openai`` provider literal (an
    OpenAI-compatible endpoint), so the provider is fixed; model/base URL
    come from ``AGENCY_LLM_*`` with the Vercel Ember preset as defaults.
    """
    return {
        "owner_id": _first(values, "AGENCY_PILOT_OWNER_ID") or DEFAULT_OWNER_ID,
        "subject_id": _first(values, "AGENCY_PILOT_SUBJECT_ID") or DEFAULT_SUBJECT_ID,
        "provider": PRESET_PROVIDER,
        "model": _first(values, "AGENCY_LLM_MODEL", "LLM_MODEL") or PRESET_MODEL,
        "base_url": _first(values, "AGENCY_LLM_BASE_URL", "LLM_BASE_URL") or PRESET_BASE_URL,
        "api_key": _first(values, "AGENCY_LLM_API_KEY", "LLM_API_KEY"),
        "temperature": 0.2,
        "timeout": 30.0,
    }


def redact_pilot_config(config: Mapping[str, object]) -> dict[str, object]:
    """Copy a pilot config for display with the API key masked."""
    redacted = dict(config)
    redacted["api_key"] = "***" if redacted.get("api_key") else None
    return redacted


def write_pilot_config(pilot_dir: Path, config: Mapping[str, object]) -> Path:
    """Write ``config.json`` inside the pilot data dir; returns its path."""
    pilot_dir.mkdir(parents=True, exist_ok=True)
    path = pilot_dir / PILOT_CONFIG_NAME
    # Fresh inode each launch: inherits the hardened dir ACL and guarantees
    # st_nlink == 1 for the pilot's _plain() check.
    path.unlink(missing_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def _current_user_grantee() -> str:
    """icacls grantee for the current user (SID preferred), or ``""``."""
    no_window = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        identity = (
            subprocess.run(
                ["whoami", "/user", "/fo", "csv", "/nh"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                creationflags=no_window,
            )
            .stdout.strip()
            .strip('"')
        )
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("USERNAME", "")
    sid = identity.split('","')[-1].strip('"') if '","' in identity else ""
    return f"*{sid}" if sid.startswith("S-") else os.environ.get("USERNAME", "")


def _restrict_file_acl(path: Path) -> bool:
    """Best-effort: restrict ``path`` to the current user only."""
    if sys.platform != "win32":
        try:
            path.chmod(0o600)
            return True
        except OSError:
            return False
    grantee = _current_user_grantee()
    if not grantee:
        return False
    try:
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{grantee}:F", "/Q"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_api_tokens(
    home: Path,
    environ: Mapping[str, str] | None = None,
    *,
    frozen: bool | None = None,
    repo_root: Path | None = None,
    log: Callable[[str], None] | None = None,
) -> str | None:
    """Resolve the ``AGENCY_API_TOKENS`` path for API/Butler children.

    Preset (``environ``, typically the merged runtime values) wins unchanged
    -- the operator-managed file is never overwritten. Else an existing
    ``<home>/api-tokens.json`` is used. Else a single-owner file is created
    (``secrets.token_urlsafe(48)``, caller ``danny``, role ``owner``; token
    value never logged/printed), but only when frozen/packaged or when
    ``home`` is not the repo root: dev repo-layout mode returns ``None``
    instead of littering the checkout with a secret. ACL failures are
    non-fatal (logged with the path only).
    """
    values = dict(os.environ) if environ is None else environ
    preset = (values.get(API_TOKENS_ENV_VAR) or "").strip()
    if preset:
        return preset
    candidate = home / API_TOKENS_FILENAME
    if candidate.is_file():
        return str(candidate)
    is_frozen = _is_frozen() if frozen is None else frozen
    if not is_frozen:
        repo = _default_repo_root() if repo_root is None else repo_root
        try:
            if home.resolve() == repo.resolve():
                return None  # dev repo mode: never create a secret in the checkout
        except OSError:
            pass
    try:
        home.mkdir(parents=True, exist_ok=True)
        payload = [{"token": secrets.token_urlsafe(48), "caller_id": "danny", "role": "owner"}]
        with candidate.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
    except FileExistsError:
        return str(candidate)  # raced with another launch; never overwrite
    except OSError:
        if log is not None:
            log(f"warning: could not create api tokens file at {candidate}")
        return None
    if log is not None:
        log(f"created owner token file: {candidate}")
    if not _restrict_file_acl(candidate) and log is not None:
        log(f"warning: could not restrict ACL on {candidate}")
    return str(candidate)


def resolve_telegram_service(enabled_flag: bool, environ: Mapping[str, str] | None = None) -> bool:
    """Telegram supervision is opt-in: flag or truthy env, default off."""
    if enabled_flag:
        return True
    values = dict(os.environ) if environ is None else environ
    return (values.get(TELEGRAM_SERVICE_ENV_VAR) or "").strip().lower() in _TRUTHY_ENV_VALUES


def _parse_telegram_allowed_user_ids(raw: str) -> list[int] | None:
    """Parse comma/space-separated positive numeric Telegram user IDs.

    Returns ``[]`` when nothing usable is present (missing/separators only)
    and ``None`` when any entry is malformed. This deliberately duplicates
    the telegram package's allowlist rule locally: the supervisor is the
    frozen entry point and must stay stdlib-light (no ``agency.telegram``
    import, which pulls dotenv/handlers in at startup).
    """
    ids: list[int] = []
    for part in re.split(r"[,\s]+", raw.strip()):
        if not part:
            continue
        if not (part.isascii() and part.isdigit()):
            return None
        value = int(part)
        if value <= 0:
            return None
        ids.append(value)
    return ids


def telegram_preflight_error(values: Mapping[str, str], enabled: bool) -> str | None:
    """Fail-fast message when telegram is on but its config is incomplete.

    Both ``TELEGRAM_BOT_TOKEN`` and a non-empty, well-formed
    ``TELEGRAM_ALLOWED_USER_IDS`` are required: the handler treats an empty
    library-level allowlist as allow-all, so a token-only bot would be open
    to every Telegram user. Presence/shape only -- values are never included
    or logged, and each message names only the offending variable.
    """
    if not enabled:
        return None
    drop_hint = f"drop --telegram-service / {TELEGRAM_SERVICE_ENV_VAR} to run without the bot"
    if not (values.get(TELEGRAM_ENV_VAR) or "").strip():
        return (
            "error: telegram service requested but TELEGRAM_BOT_TOKEN is not set. "
            f"Set it in the runtime .env, or {drop_hint}."
        )
    allowed_ids = _parse_telegram_allowed_user_ids(values.get(TELEGRAM_ALLOWED_ENV_VAR) or "")
    if allowed_ids is None:
        return (
            "error: telegram service requested but TELEGRAM_ALLOWED_USER_IDS is malformed "
            "(expected comma/space-separated positive numeric Telegram user IDs). "
            f"Fix it in the runtime .env, or {drop_hint}."
        )
    if not allowed_ids:
        return (
            "error: telegram service requested but TELEGRAM_ALLOWED_USER_IDS is not set. "
            "Set it to comma/space-separated numeric Telegram user ID(s) in the runtime "
            f".env, or {drop_hint}. Without an allowlist the bot would be open to everyone."
        )
    return None


def _harden_pilot_dir(path: Path) -> bool:
    """Make the pilot dir ACL-private on Windows (pilot_launcher requires it).

    Best-effort: on failure the pilot's own fixed error surfaces at spawn.
    Only ever called on the supervisor-owned runtime pilot dir.
    """
    if sys.platform != "win32":
        path.mkdir(parents=True, exist_ok=True)
        try:
            path.chmod(0o700)
        except OSError:
            return False
        return True
    no_window = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        grantee = _current_user_grantee()
        if not grantee:
            return False
        # Directory only (no /T): the pilot's _plain() requires st_nlink == 1
        # on its files, and recursive icacls rewrites them badly on some
        # filesystems. Files created afterwards inherit this private ACL.
        result = subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                f"{grantee}:(OI)(CI)F",
                "/grant:r",
                "*S-1-5-18:(OI)(CI)F",
                "/grant:r",
                "*S-1-5-32-544:(OI)(CI)F",
                "/Q",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            creationflags=no_window,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# --------------------------------------------------------------------------- #
# Child process plumbing
# --------------------------------------------------------------------------- #


@dataclass
class _Child:
    name: str
    command: list[str]
    health_urls: list[str]
    log_path: Path
    pid_path: Path
    proc: subprocess.Popen[bytes] | None = None
    log_handle: BinaryIO | None = None


def _serve_command(
    frozen: bool,
    name: str,
    *,
    port: int | None = None,
    pilot_config: Path | None = None,
    pilot_dir: Path | None = None,
) -> list[str]:
    if name == "telegram":
        # Poller: no port/host. Frozen re-enters self; dev runs the
        # top-level ``telegram_bot`` module (src on PYTHONPATH, see
        # scripts/run_telegram_bot.py / docker-compose `-m telegram_bot`).
        if frozen:
            return [sys.executable, "--serve", "telegram"]
        return [sys.executable, "-m", "telegram_bot"]
    assert port is not None
    if frozen:
        command = [sys.executable, "--serve", name, "--host", HOST, "--port", str(port)]
        if name == "pilot":
            assert pilot_config is not None and pilot_dir is not None
            command += ["--config", str(pilot_config), "--data-dir", str(pilot_dir)]
        return command
    if name == "pilot":
        assert pilot_config is not None and pilot_dir is not None
        return [
            sys.executable,
            "-m",
            "agency.prototype.pilot_launcher",
            "--config",
            str(pilot_config),
            "--data-dir",
            str(pilot_dir),
            "--host",
            HOST,
            "--port",
            str(port),
        ]
    module = {"api": "agency.api.server:app", "butler": "agency.butler.server:app"}[name]
    return [sys.executable, "-m", "uvicorn", module, "--host", HOST, "--port", str(port)]


def _api_tokens_path_for_child(
    home: Path, values: Mapping[str, str], explicit: str | None
) -> str | None:
    """Preset/explicit first, then an existing ``<home>/api-tokens.json``.

    Never creates a file (that is ``ensure_api_tokens``' job, once per run).
    """
    if explicit:
        return explicit
    preset = (values.get(API_TOKENS_ENV_VAR) or "").strip()
    if preset:
        return preset
    candidate = home / API_TOKENS_FILENAME
    return str(candidate) if candidate.is_file() else None


def _child_env(
    home: Path,
    values: Mapping[str, str],
    ports: Mapping[str, int],
    *,
    frozen: bool,
    repo: Path,
    service: str | None = None,
    api_tokens: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    data_dir = home / "data"
    for env_var, filename in _DATA_FILES:
        env[env_var] = str(data_dir / filename)
    env["BUTLER_PORT"] = str(ports["butler"])
    for key in _PROPAGATED_ENV_KEYS:
        if values.get(key):
            env[key] = values[key]
    # API tokens: only API/Butler (legacy service=None keeps the old shared
    # behaviour). Pilot (own owner.token) and telegram never receive them.
    if service is None or service in ("api", "butler"):
        token_path = _api_tokens_path_for_child(home, values, api_tokens)
        if token_path:
            env[API_TOKENS_ENV_VAR] = token_path
    else:
        env.pop(API_TOKENS_ENV_VAR, None)
    # Telegram token: only the telegram child (runtime .env -> child env).
    if service is None or service == "telegram":
        for key in _TELEGRAM_ENV_KEYS:
            if values.get(key):
                env[key] = values[key]
    elif service in ("api", "butler", "pilot"):
        for key in _TELEGRAM_ENV_KEYS:
            env.pop(key, None)
    if not frozen:
        src = repo / "src"
        if src.is_dir():
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{src}{os.pathsep}{existing}" if existing else str(src)
    return env


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        # Loopback health URLs built by the supervisor itself.
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return bool(200 <= response.status < 400)
    except urllib.error.HTTPError as exc:
        return exc.code < 500 and exc.code != 404
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _wait_healthy(child: _Child, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if child.proc is not None and child.proc.poll() is not None:
            return False
        if any(_http_ok(url) for url in child.health_urls):
            return True
        time.sleep(0.4)
    return False


def _wait_alive(child: _Child, timeout_s: float = _TELEGRAM_STARTUP_ALIVE_S) -> bool:
    """Gate for children with no HTTP health surface (telegram poller):
    the process must simply still be alive after the startup window."""
    if child.proc is None:
        return False
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if child.proc.poll() is not None:
            return False
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    return child.proc.poll() is None


def _stop_child(child: _Child, timeout_s: float = 10.0) -> None:
    proc = child.proc
    if proc is None:
        return
    if proc.poll() is None:
        try:
            if sys.platform == "win32":
                # CTRL_C_EVENT is translated to SIGINT by Python children
                # (uvicorn/pilot shut down gracefully); CTRL_BREAK is not.
                proc.send_signal(signal.CTRL_C_EVENT)
            else:
                proc.send_signal(signal.SIGTERM)
        except (OSError, ValueError):
            try:
                proc.terminate()
            except OSError:
                pass
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
    if child.log_handle is not None:
        try:
            child.log_handle.close()
        except OSError:
            pass
        child.log_handle = None
    child.pid_path.unlink(missing_ok=True)


class _WindowsJob:
    """Job Object with KILL_ON_JOB_CLOSE so children never outlive us."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform == "win32":
            self._handle = self._create()

    @staticmethod
    def _create() -> int | None:
        try:
            import ctypes

            class _BasicLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("per_process_user_time_limit", ctypes.c_int64),
                    ("per_job_user_time_limit", ctypes.c_int64),
                    ("limit_flags", ctypes.c_uint32),
                    ("minimum_working_set_size", ctypes.c_size_t),
                    ("maximum_working_set_size", ctypes.c_size_t),
                    ("active_process_limit", ctypes.c_uint32),
                    ("affinity", ctypes.c_size_t),
                    ("priority_class", ctypes.c_uint32),
                    ("scheduling_class", ctypes.c_uint32),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [(f"field_{index}", ctypes.c_uint64) for index in range(6)]

            class _ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("basic_limit_information", _BasicLimitInformation),
                    ("io_info", _IoCounters),
                    ("process_memory_limit", ctypes.c_size_t),
                    ("job_memory_limit", ctypes.c_size_t),
                    ("peak_process_memory_used", ctypes.c_size_t),
                    ("peak_job_memory_used", ctypes.c_size_t),
                ]

            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            info = _ExtendedLimitInformation()
            info.basic_limit_information.limit_flags = 0x00002000  # KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                handle, 9, ctypes.byref(info), ctypes.sizeof(info)
            )
            if not ok:
                kernel32.CloseHandle(handle)
                return None
            return int(handle)
        except (OSError, AttributeError, ValueError):
            return None

    def assign(self, proc: subprocess.Popen[bytes]) -> bool:
        """Assign one spawned child to the job (children are assigned, not us:

        a supervisor already inside a job -- e.g. launched by a harness --
        cannot re-assign itself, but child assignment works everywhere.
        """
        if self._handle is None:
            return False
        handle = getattr(proc, "_handle", None)
        if not isinstance(handle, int):
            return False
        try:
            import ctypes

            return bool(ctypes.windll.kernel32.AssignProcessToJobObject(self._handle, handle))
        except (OSError, AttributeError):
            return False

    def close(self) -> None:
        if self._handle is not None:
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(self._handle)
            except (OSError, AttributeError):
                pass
            self._handle = None


def _install_console_stop_handler(stop_event: threading.Event) -> object:
    """Windows console handler: CTRL_BREAK/CLOSE must set the stop event.

    CPython does not translate CTRL_BREAK_EVENT to a SIGINT handler (the
    process just exits with STATUS_CONTROL_C_EXIT), so a native
    ``SetConsoleCtrlHandler`` is the only way to shut down gracefully when
    stopped from another console. Returns an unregister callable (or None).
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint32)

        def _handler(ctrl_type: int) -> bool:
            if ctrl_type in (0, 1, 2):  # CTRL_C / CTRL_BREAK / CTRL_CLOSE
                stop_event.set()
                return True
            return False

        callback = callback_type(_handler)
        kernel32 = ctypes.windll.kernel32
        if not kernel32.SetConsoleCtrlHandler(callback, True):
            return None

        def _uninstall() -> None:
            try:
                kernel32.SetConsoleCtrlHandler(callback, False)
            except (OSError, AttributeError):
                pass

        # The returned closure keeps ``callback`` alive while referenced.
        return _uninstall
    except (OSError, AttributeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Internal --serve targets (frozen re-exec; no supervisor logic runs here)
# --------------------------------------------------------------------------- #


def _serve_target(args: Sequence[str]) -> int:
    if not args:
        print("usage: --serve <api|butler|pilot|telegram> [options]", file=sys.stderr)
        return 2
    target, rest = args[0], list(args[1:])
    parser = argparse.ArgumentParser(prog=f"Agency --serve {target}")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--data-dir", default=None)
    parsed = parser.parse_args(rest)
    if target == "telegram":
        # Top-level poller module (``python -m telegram_bot`` in dev);
        # its __main__ block runs the async main(). No port/host used.
        runpy.run_module("telegram_bot", run_name="__main__")
        return 0
    if parsed.port is None:
        print(f"--serve {target} requires --port", file=sys.stderr)
        return 2
    if target in ("api", "butler"):
        import uvicorn

        module = "agency.api.server:app" if target == "api" else "agency.butler.server:app"
        uvicorn.run(module, host=parsed.host, port=parsed.port, workers=1)
        return 0
    if target == "pilot":
        if not parsed.config or not parsed.data_dir:
            print("--serve pilot requires --config and --data-dir", file=sys.stderr)
            return 2
        # Must be the first agency import in this process (dotenv policy).
        from agency.prototype.pilot_launcher import main as pilot_main

        return pilot_main(
            [
                "--config",
                parsed.config,
                "--data-dir",
                parsed.data_dir,
                "--host",
                parsed.host,
                "--port",
                str(parsed.port),
            ]
        )
    print(f"unknown --serve target: {target}", file=sys.stderr)
    return 2


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #


def run_supervisor(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="Agency", description=__doc__.splitlines()[0])
    parser.add_argument("--home", default=None, help="runtime home (default: see module docstring)")
    parser.add_argument("--pilot-data-dir", default=None, help="isolated pilot data dir")
    parser.add_argument("--api-port", type=int, default=None)
    parser.add_argument("--butler-port", type=int, default=None)
    parser.add_argument("--pilot-port", type=int, default=None)
    parser.add_argument("--no-browser", action="store_true", help="do not open the pilot UI")
    parser.add_argument("--no-prompt", action="store_true", help="never prompt for an API key")
    parser.add_argument(
        "--telegram-service",
        action="store_true",
        help=(
            "also supervise the telegram bot (default off; needs "
            "TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS)"
        ),
    )
    parser.add_argument("--startup-timeout", type=float, default=90.0)
    args = parser.parse_args(argv)

    frozen = _is_frozen()
    repo = _default_repo_root()
    home = resolve_home(args.home)
    pilot_dir = resolve_pilot_dir(home, args.pilot_data_dir)
    logs_dir = home / "logs"
    pids_dir = home / "pids"
    for directory in (home, home / "data", logs_dir, pids_dir):
        directory.mkdir(parents=True, exist_ok=True)

    supervisor_log = logs_dir / "supervisor.log"

    def log(message: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {message}"
        print(line, flush=True)
        try:
            with supervisor_log.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    env_path, created = ensure_env_file(home)
    if created:
        log(f"first run: created {env_path} from template (no key configured yet)")
    values = read_env_values(home)

    # Opt-in telegram: fail fast BEFORE any port probe or child spawn.
    telegram_enabled = resolve_telegram_service(args.telegram_service, values)
    telegram_error = telegram_preflight_error(values, telegram_enabled)
    if telegram_error is not None:
        log(telegram_error)
        return 2

    # API tokens for API/Butler children (preset wins; see ensure_api_tokens).
    api_tokens = ensure_api_tokens(home, values, frozen=frozen, repo_root=repo, log=log)

    try:
        ports = resolve_ports(
            values, api=args.api_port, butler=args.butler_port, pilot=args.pilot_port
        )
    except ValueError as exc:
        log(f"error: {exc}")
        return 2

    # Pilot isolation preflight: its launcher refuses dirs inside the
    # installation/repo tree; fail here with a clearer message than its.
    install_root = Path(getattr(sys, "_MEIPASS", "")) if frozen else repo
    if (
        install_root
        and str(install_root)
        and pilot_dir.resolve().is_relative_to(install_root.resolve())
    ):
        log(
            "error: pilot data dir must be outside the install/repo tree "
            f"(got {pilot_dir}). Pass --pilot-data-dir or --home outside the checkout."
        )
        return 2

    busy = find_busy_ports(ports.values())
    if busy:
        log(
            f"error: port(s) already in use: {', '.join(str(p) for p in busy)}. "
            "Stop the other process or pass --api-port/--butler-port/--pilot-port."
        )
        return 2

    api_key = _first(values, "AGENCY_LLM_API_KEY", "LLM_API_KEY")
    if not _key_shape_ok(api_key):
        if not args.no_prompt and sys.stdin.isatty():
            entered = getpass.getpass(
                f"Enter your Vercel AI Gateway API key (stored only in {env_path}): "
            ).strip()
            if entered:
                set_env_value(env_path, "AGENCY_LLM_API_KEY", entered)
                values["AGENCY_LLM_API_KEY"] = entered
                api_key = entered
        if not _key_shape_ok(api_key):
            log(
                "error: no usable API key configured. The pilot requires one and "
                f"will not start without it. Edit {env_path} and set "
                "AGENCY_LLM_API_KEY=<your key>, then relaunch."
            )
            return 2

    pilot_config = build_pilot_config(values)
    # Harden BEFORE writing config.json so the file inherits the private ACL
    # (and keeps st_nlink == 1, which the pilot's _plain() requires).
    pilot_dir.mkdir(parents=True, exist_ok=True)
    if not _harden_pilot_dir(pilot_dir):
        log(
            f"warning: could not fully harden pilot dir ACLs ({pilot_dir}); "
            "the pilot may refuse to start"
        )
    config_path = write_pilot_config(pilot_dir, pilot_config)
    log(f"home={home} pilot_dir={pilot_dir}")
    log(f"pilot config: {json.dumps(redact_pilot_config(pilot_config), sort_keys=True)}")

    specs: list[tuple[str, list[str], list[str]]] = [
        (
            "api",
            _serve_command(frozen, "api", port=ports["api"], pilot_config=None, pilot_dir=None),
            [f"http://{HOST}:{ports['api']}/v1/health"],
        ),
        (
            "butler",
            _serve_command(
                frozen, "butler", port=ports["butler"], pilot_config=None, pilot_dir=None
            ),
            [f"http://{HOST}:{ports['butler']}/v1/health"],
        ),
        (
            "pilot",
            _serve_command(
                frozen,
                "pilot",
                port=ports["pilot"],
                pilot_config=config_path,
                pilot_dir=pilot_dir,
            ),
            [f"http://{HOST}:{ports['pilot']}/healthz", f"http://{HOST}:{ports['pilot']}/pilot"],
        ),
    ]
    if telegram_enabled:
        # Last: spawned only after pilot is healthy; no HTTP health surface,
        # so its gate is process-alive (handled in the spawn loop below).
        specs.append(("telegram", _serve_command(frozen, "telegram"), []))
    children: dict[str, _Child] = {}
    for name, command, health_urls in specs:
        child = _Child(
            name=name,
            command=command,
            health_urls=health_urls,
            log_path=logs_dir / f"{name}.log",
            pid_path=pids_dir / f"{name}.pid",
        )
        children[name] = child

    stop_event = threading.Event()

    def _request_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    try:
        signal.signal(signal.SIGINT, _request_stop)
        signal.signal(signal.SIGTERM, _request_stop)
    except (ValueError, OSError):
        pass  # not the main thread (tests); Ctrl+C via KeyboardInterrupt below
    uninstall_console = _install_console_stop_handler(stop_event)

    job = _WindowsJob()
    if sys.platform == "win32" and job._handle is None:
        log(
            "warning: could not create Windows Job Object; children may outlive a killed supervisor"
        )

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    started: list[_Child] = []
    exit_code = 0
    job_assign_warned = False
    try:
        # Health-gated sequential spawn: API and Butler share tasks.db and
        # race its schema/WAL init if started at the same instant.
        for child in children.values():
            if stop_event.is_set():
                exit_code = 130
                break
            handle = child.log_path.open("ab", buffering=0)
            child.log_handle = handle
            child_env = _child_env(
                home,
                values,
                ports,
                frozen=frozen,
                repo=repo,
                service=child.name,
                api_tokens=api_tokens,
            )
            proc = subprocess.Popen(
                child.command,
                cwd=str(home),
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            child.proc = proc
            child.pid_path.write_text(str(proc.pid), encoding="utf-8")
            started.append(child)
            if job._handle is not None and not job.assign(proc) and not job_assign_warned:
                job_assign_warned = True
                log("warning: could not assign a child to the Windows Job Object")
            log(f"started {child.name} (pid {proc.pid}, log {child.log_path})")
            if child.health_urls:
                healthy = _wait_healthy(child, args.startup_timeout)
            else:
                healthy = _wait_alive(child)
            if not healthy:
                code = child.proc.poll() if child.proc else None
                log(
                    f"error: {child.name} failed to become healthy "
                    f"(exit={code}); see {child.log_path}"
                )
                exit_code = 1
                break
            if child.health_urls:
                log(f"healthy: {child.name} {' '.join(child.health_urls)}")
            else:
                log(f"healthy: {child.name} (process alive after startup window)")

        if exit_code == 0:
            pilot_url = f"http://{HOST}:{ports['pilot']}/pilot"
            if not args.no_browser:
                try:
                    webbrowser.open(pilot_url)
                except (webbrowser.Error, OSError) as exc:
                    log(f"warning: could not open browser ({type(exc).__name__})")
            log(f"all services up. Pilot UI: {pilot_url} (Ctrl+C to stop)")

            while not stop_event.is_set():
                dead = next(
                    (c for c in started if c.proc is not None and c.proc.poll() is not None),
                    None,
                )
                if dead is not None and dead.proc is not None:
                    log(
                        f"error: {dead.name} exited early (code={dead.proc.poll()}); "
                        f"see {dead.log_path}"
                    )
                    exit_code = 1
                    break
                stop_event.wait(0.5)
    except KeyboardInterrupt:
        exit_code = 130
    finally:
        for child in reversed(started):
            _stop_child(child)
        if callable(uninstall_console):
            uninstall_console()
        job.close()
        if exit_code == 0:
            log("stopped cleanly")
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    frozen = _is_frozen()
    if frozen:
        import multiprocessing

        multiprocessing.freeze_support()
    if args and args[0] == "--serve":
        return _serve_target(args[1:])
    return run_supervisor(args)


if __name__ == "__main__":
    raise SystemExit(main())
