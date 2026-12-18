"""Resolve one Forge deployment configuration shared by every consumer.

The Forge job ledger is opened from several surfaces - the Agency CLI, the
owner pilot, Butler and the Forge MCP server. Each used to resolve its own
path (a ``--db`` default relative to the current directory, a pilot data
directory, a Butler environment variable, an MCP tool argument), so two
surfaces started from different working directories could silently read two
different databases, and an integrated deployment could open a brand-new
empty queue instead of the real ledger.

This module resolves the deployment once: absolute repository and job
database paths, a gateway ledger that is never the job database, an opaque
deployment identifier safe to show ordinary users, and stable problem codes
for conflicting or missing configuration reported *before* any database is
opened. Explicit overrides (isolated tests, standalone CLI runs) are
preserved, and two databases are never merged automatically.

Nothing here opens a database, starts a process or touches the network.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ENV_JOB_DB = "AGENCY_FORGE_DB"
ENV_REPOSITORY = "AGENCY_FORGE_REPO"
ENV_GATEWAY_DB = "AGENCY_FORGE_GATEWAY_DB"
ENV_MODE = "AGENCY_FORGE_MODE"

MODE_INTEGRATED = "integrated"
MODE_ISOLATED = "isolated"

DEFAULT_GATEWAY_DB_NAME = "butler_gateway.db"

# Stable problem codes. They never embed a filesystem path, so they are safe
# in logs and in the ordinary-user view.
PROBLEM_MODE_INVALID = "mode_invalid"
PROBLEM_JOB_DB_MISSING = "job_db_missing"
PROBLEM_JOB_DB_CONFLICT = "job_db_conflict"
PROBLEM_JOB_DB_DIRECTORY_MISSING = "job_db_directory_missing"
PROBLEM_JOB_DB_NOT_FOUND = "job_db_not_found"
PROBLEM_REPOSITORY_MISSING = "repository_missing"
PROBLEM_REPOSITORY_CONFLICT = "repository_conflict"
PROBLEM_REPOSITORY_NOT_FOUND = "repository_not_found"
PROBLEM_GATEWAY_DB_CONFLICT = "gateway_db_conflict"
PROBLEM_GATEWAY_DB_SHARED = "gateway_db_shared"


class ForgeDeploymentError(RuntimeError):
    """Raised when a deployment is requested but is not usable."""


@dataclass(frozen=True, slots=True)
class ForgeServiceTarget:
    """The resolved paths a startup composition needs to build the service."""

    deployment_id: str
    job_db: Path
    repository: Path


@dataclass(frozen=True, slots=True)
class ForgeDeployment:
    """One resolved deployment configuration.

    ``job_db``, ``repository`` and ``gateway_db`` are operator-facing paths;
    :meth:`public_view` is the only shape ordinary users should see.
    """

    mode: str
    job_db: Path | None
    repository: Path | None
    gateway_db: Path | None
    deployment_id: str
    problems: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """True when the configuration is complete and internally consistent."""
        return not self.problems

    @property
    def unavailable_reason(self) -> str | None:
        """Explicit unavailability for a service, or None when one can be built.

        Missing paths are named without exposing where they would live.
        """
        if self.problems:
            return "forge_unavailable:" + ",".join(self.problems)
        missing = [
            name
            for name, value in (("job_db", self.job_db), ("repository", self.repository))
            if value is None
        ]
        if missing:
            return "forge_unavailable:" + ",".join(f"{name}_missing" for name in missing)
        return None

    def require_ready(self) -> ForgeDeployment:
        """Return self or refuse with the recorded problem codes."""
        if not self.ready:
            raise ForgeDeploymentError(self.unavailable_reason or "forge_unavailable")
        return self

    def service_target(self) -> ForgeServiceTarget | None:
        """Return the startup composition target, or None when unavailable."""
        if self.unavailable_reason is not None:
            return None
        assert self.job_db is not None and self.repository is not None
        return ForgeServiceTarget(
            deployment_id=self.deployment_id,
            job_db=self.job_db,
            repository=self.repository,
        )

    def public_view(self) -> dict[str, object]:
        """Opaque, ordinary-user-safe summary: never a filesystem path."""
        return {
            "deployment_id": self.deployment_id,
            "mode": self.mode,
            "ready": self.ready,
            "problems": list(self.problems),
            "job_db_configured": self.job_db is not None,
            "repository_configured": self.repository is not None,
        }


def _env_text(value: object) -> str:
    """Read one environment value as trimmed text (Path values normalized)."""
    if value is None:
        return ""
    if isinstance(value, Path):
        return str(value).strip()
    return value.strip() if isinstance(value, str) else ""


def _explicit(value: str | Path | None) -> str | Path | None:
    """Treat blank explicit strings as unset, never as the current directory."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _absolute(value: str | Path, base: Path) -> Path:
    """Resolve one path against ``base`` without requiring it to exist."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return Path(os.path.normpath(str(path)))


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


def _deployment_id(job_db: Path | None) -> str:
    """Opaque identity of the ledger a deployment serves (never the path itself)."""
    if job_db is None:
        return "forge-unconfigured"
    digest = hashlib.sha256(os.path.normcase(str(job_db)).encode("utf-8")).hexdigest()
    return f"forge-{digest[:12]}"


def resolve_deployment(
    *,
    job_db: str | Path | None = None,
    repository: str | Path | None = None,
    gateway_db: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    mode: str | None = None,
    create: bool = False,
) -> ForgeDeployment:
    """Resolve the one deployment configuration for this process.

    Precedence per value: explicit argument > environment
    (``AGENCY_FORGE_DB`` / ``AGENCY_FORGE_REPO`` / ``AGENCY_FORGE_GATEWAY_DB``).
    Relative paths are made absolute against ``cwd`` (default: the process
    working directory) so every consumer agrees regardless of where it runs.

    Mode: explicit argument > ``AGENCY_FORGE_MODE`` > ``integrated`` when any
    canonical variable is set, else ``isolated``. Isolated deployments (tests,
    standalone CLI runs) keep their explicit overrides and require nothing to
    exist. Integrated deployments report conflicts or missing configuration
    instead of silently opening a new empty queue; ``create=True`` is the
    explicit opt-in for first-time initialization.

    The gateway ledger defaults beside the job database but is always a
    separate file. Databases are never merged.
    """
    mapping: Mapping[str, str] = os.environ if env is None else env
    base = Path.cwd() if cwd is None else _absolute(cwd, Path.cwd())

    problems: list[str] = []
    requested_mode = (_env_text(mode) or _env_text(mapping.get(ENV_MODE))).lower()
    if requested_mode in (MODE_INTEGRATED, MODE_ISOLATED):
        resolved_mode = requested_mode
    elif requested_mode:
        # A typo must not silently downgrade a deployment to isolated.
        problems.append(PROBLEM_MODE_INVALID)
        resolved_mode = MODE_INTEGRATED
    else:
        integrated_env = any(
            _env_text(mapping.get(name)) for name in (ENV_JOB_DB, ENV_REPOSITORY, ENV_GATEWAY_DB)
        )
        resolved_mode = MODE_INTEGRATED if integrated_env else MODE_ISOLATED

    env_job = _env_text(mapping.get(ENV_JOB_DB))
    env_repository = _env_text(mapping.get(ENV_REPOSITORY))
    env_gateway = _env_text(mapping.get(ENV_GATEWAY_DB))

    explicit_job = _explicit(job_db)
    explicit_repository = _explicit(repository)
    explicit_gateway = _explicit(gateway_db)

    job_value = explicit_job if explicit_job is not None else (env_job or None)
    repository_value = (
        explicit_repository if explicit_repository is not None else (env_repository or None)
    )
    gateway_value = explicit_gateway if explicit_gateway is not None else (env_gateway or None)

    job_path = _absolute(job_value, base) if job_value is not None else None
    repository_path = _absolute(repository_value, base) if repository_value is not None else None
    gateway_path = _absolute(gateway_value, base) if gateway_value is not None else None
    if gateway_path is None and job_path is not None:
        gateway_path = job_path.with_name(DEFAULT_GATEWAY_DB_NAME)

    if resolved_mode == MODE_INTEGRATED:
        if (
            explicit_job is not None
            and env_job
            and not _same_path(_absolute(explicit_job, base), _absolute(env_job, base))
        ):
            problems.append(PROBLEM_JOB_DB_CONFLICT)
        if (
            explicit_repository is not None
            and env_repository
            and not _same_path(
                _absolute(explicit_repository, base), _absolute(env_repository, base)
            )
        ):
            problems.append(PROBLEM_REPOSITORY_CONFLICT)
        if (
            explicit_gateway is not None
            and env_gateway
            and not _same_path(_absolute(explicit_gateway, base), _absolute(env_gateway, base))
        ):
            problems.append(PROBLEM_GATEWAY_DB_CONFLICT)
        if job_path is None:
            problems.append(PROBLEM_JOB_DB_MISSING)
        if repository_path is None:
            problems.append(PROBLEM_REPOSITORY_MISSING)

    if job_path is not None and gateway_path is not None and _same_path(job_path, gateway_path):
        problems.append(PROBLEM_GATEWAY_DB_SHARED)

    if resolved_mode == MODE_INTEGRATED:
        if repository_path is not None and not repository_path.is_dir():
            problems.append(PROBLEM_REPOSITORY_NOT_FOUND)
        if job_path is not None:
            if not job_path.parent.is_dir():
                problems.append(PROBLEM_JOB_DB_DIRECTORY_MISSING)
            elif job_path.is_dir() or (not job_path.exists() and not create):
                problems.append(PROBLEM_JOB_DB_NOT_FOUND)

    return ForgeDeployment(
        mode=resolved_mode,
        job_db=job_path,
        repository=repository_path,
        gateway_db=gateway_path,
        deployment_id=_deployment_id(job_path),
        problems=tuple(dict.fromkeys(problems)),
    )


__all__ = [
    "DEFAULT_GATEWAY_DB_NAME",
    "ENV_GATEWAY_DB",
    "ENV_JOB_DB",
    "ENV_MODE",
    "ENV_REPOSITORY",
    "MODE_INTEGRATED",
    "MODE_ISOLATED",
    "ForgeDeployment",
    "ForgeDeploymentError",
    "ForgeServiceTarget",
    "resolve_deployment",
]
