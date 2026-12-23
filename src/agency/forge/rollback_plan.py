"""Bounded, fail-closed rollback plan for Phase 3b deployment readiness."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

MAX_STRING_CHARS = 200
MAX_STEPS = 20
MAX_CAVEATS = 20
MAX_FILE_BYTES = 1_000_000
MAX_REASONS = 8

_SECRET_KEY_MARKERS = ("token", "password", "api_key", "secret", "credential", "private_key")
_SECRET_VALUE_MARKERS = ("sk-", "AKIA")
_GENERIC_OWNERS = frozenset({"", "human", "owner", "admin", "auto", "system"})
_GENERIC_EVIDENCE = frozenset({"", "human", "owner", "admin", "auto", "system", "none", "n/a"})
_PROD_TOKENS = frozenset({"prod", "production"})
_ALLOWED_FIELDS = frozenset(
    {"plan_id", "target", "owner", "steps", "rehearsed_at", "verified", "caveats"}
)

BoundedString = Annotated[str, Field(min_length=1, max_length=MAX_STRING_CHARS)]
OptionalBoundedString = Annotated[str, Field(max_length=MAX_STRING_CHARS)]


class RollbackPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: BoundedString
    target: BoundedString
    owner: BoundedString
    steps: tuple[BoundedString, ...] = Field(min_length=1, max_length=MAX_STEPS)
    rehearsed_at: OptionalBoundedString = ""
    verified: bool = False
    caveats: tuple[OptionalBoundedString, ...] = Field(
        default_factory=tuple, max_length=MAX_CAVEATS
    )


def _check_string(value: object, field: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field}: must be a string")  # noqa: TRY004
    if not value.strip():
        raise ValueError(f"{field}: must be a non-empty string")
    if len(value) > MAX_STRING_CHARS:
        raise ValueError(f"{field}: exceeds {MAX_STRING_CHARS} characters")


def _check_keys(data: Mapping[Any, Any]) -> None:
    for key in data:
        if not isinstance(key, str):
            raise ValueError("rollback plan keys must be strings")  # noqa: TRY004
        if any(marker in key.casefold() for marker in _SECRET_KEY_MARKERS):
            raise ValueError(f"{key}: secret-looking keys are not allowed in a rollback plan")
        if key not in _ALLOWED_FIELDS:
            raise ValueError(f"unknown rollback plan field: {key}")


def _check_steps(steps: object) -> None:
    if not isinstance(steps, list):
        raise ValueError("steps: must be a list of non-empty strings")  # noqa: TRY004
    if not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"steps: must contain between 1 and {MAX_STEPS} entries")
    for index, step in enumerate(steps):
        _check_string(step, f"steps[{index}]")


def _check_caveats(caveats: object) -> None:
    if not isinstance(caveats, list):
        raise ValueError("caveats: must be a list of strings")  # noqa: TRY004
    if len(caveats) > MAX_CAVEATS:
        raise ValueError(f"caveats: exceeds {MAX_CAVEATS} entries")
    for index, caveat in enumerate(caveats):
        if not isinstance(caveat, str):
            raise ValueError(f"caveats[{index}]: must be a string")  # noqa: TRY004
        if len(caveat) > MAX_STRING_CHARS:
            raise ValueError(f"caveats[{index}]: exceeds {MAX_STRING_CHARS} characters")


def _check_secret_values(data: Mapping[Any, Any]) -> None:
    for key, value in data.items():
        if isinstance(value, str) and any(m in value for m in _SECRET_VALUE_MARKERS):
            raise ValueError(f"{key}: must not contain secret-like values")


def _validate_data(data: object) -> RollbackPlan:
    if not isinstance(data, Mapping):
        raise ValueError("rollback plan must be a JSON object")  # noqa: TRY004
    _check_keys(data)
    for field in ("plan_id", "target", "owner", "steps"):
        if field not in data:
            raise ValueError(f"missing required rollback plan field: {field}")
    for field in ("plan_id", "target", "owner", "rehearsed_at"):
        if field in data:
            _check_string(data[field], field)
    owner = data["owner"]
    if owner.strip().casefold() in _GENERIC_OWNERS:
        raise ValueError("owner: a named human owner is required")
    _check_steps(data["steps"])
    if "verified" in data and type(data["verified"]) is not bool:
        raise ValueError("verified: must be a boolean")
    if "caveats" in data:
        _check_caveats(data["caveats"])
    _check_secret_values(data)
    return RollbackPlan(**{key: data[key] for key in data if key in _ALLOWED_FIELDS})


def _resolve_under_base(path: str | Path, base_dir: str | Path | None) -> Path:
    candidate = Path(path)
    if candidate.is_absolute() or candidate.drive:
        raise ValueError("absolute paths are not allowed for rollback plans")
    if ".." in candidate.parts:
        raise ValueError("path traversal ('..') is not allowed for rollback plans")
    base = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
    resolved = (base / candidate).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError("rollback plan path escapes the base directory")
    return resolved


def load_rollback_plan(path: str | Path, *, base_dir: str | Path | None = None) -> RollbackPlan:
    resolved = _resolve_under_base(path, base_dir)
    raw = resolved.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"rollback plan file exceeds {MAX_FILE_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed JSON in rollback plan: {exc}") from exc
    return _validate_data(data)


def _is_prod_target(target: str) -> bool:
    tokens = re.split(r"[^a-z0-9]+", target.strip().casefold())
    return any(token in _PROD_TOKENS for token in tokens)


def validate_rollback_plan(plan: RollbackPlan) -> tuple[bool, tuple[str, ...]]:
    reasons: list[str] = []
    if not plan.owner.strip() or plan.owner.strip().casefold() in _GENERIC_OWNERS:
        reasons.append("owner: a named human owner is required")
    if not 1 <= len(plan.steps) <= MAX_STEPS:
        reasons.append(f"steps: must contain between 1 and {MAX_STEPS} steps")
    elif any(not step.strip() for step in plan.steps):
        reasons.append("steps: every step must be a non-empty string")
    if _is_prod_target(plan.target):
        if not plan.rehearsed_at.strip():
            reasons.append("prod target requires a rehearsed_at value before deploy")
        if not plan.verified:
            reasons.append("prod target requires verified=True after a rehearsal")
    bounded = tuple(reason[:MAX_STRING_CHARS] for reason in reasons[:MAX_REASONS])
    return (not bounded, bounded)


def _check_evidence(value: object, field: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field}: must be a string")  # noqa: TRY004
    text = value.strip()
    if not text or text.casefold() in _GENERIC_EVIDENCE:
        raise ValueError(f"{field}: concrete rehearsal evidence is required")
    if len(text) > MAX_STRING_CHARS:
        raise ValueError(f"{field}: exceeds {MAX_STRING_CHARS} characters")


def mark_rehearsed(plan: RollbackPlan, evidence_ref: str, *, at: str) -> RollbackPlan:
    _check_evidence(evidence_ref, "evidence_ref")
    _check_string(at, "at")
    return plan.model_copy(update={"rehearsed_at": at, "verified": True})


def observed_rehearsal_time(proof: object) -> str:
    """Return the observed restoration time, or raise.

    A plan alone (no executed proof), or a simulated rehearsal, never satisfies
    the rehearsal requirement: only an observed run on an authorized target
    with a recorded restoration may feed `mark_rehearsed`.
    """
    if proof is None:
        raise ValueError("a plan alone is not a rehearsal; run it on a target first")
    if bool(getattr(proof, "simulated", True)):
        raise ValueError("a simulated rehearsal is not observed evidence")
    if str(getattr(proof, "gate", "")) != "PASS":
        raise ValueError(f"the rehearsal did not pass: gate={getattr(proof, 'gate', '')!r}")
    restored = str(getattr(proof, "restored_at", "") or "").strip()
    if not restored:
        raise ValueError("the proof records no observed restoration")
    return restored


__all__ = [
    "RollbackPlan",
    "load_rollback_plan",
    "mark_rehearsed",
    "validate_rollback_plan",
]
