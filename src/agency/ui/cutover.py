"""Cutover and rollback guards for the unified TUI (T13).

The cutover itself is an owner decision: it requires passing T12, owner
review of the breaking changes and the production release gates. This module
only *enforces* those prerequisites and records the stop and rollback rules,
so the switch cannot be flipped early and a bad rollout is stopped quickly.

Rollback rules encoded here:

* disable the preview switch before cutover;
* on rollback, restore the last approved package and configuration, keep the
  server ledgers intact and reconcile pending references before retesting;
* never silently fall back to the previous auto-build path after an
  authentication or transport failure - if the prior path is unsafe, disable
  it and keep only authorized scriptable operations.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Final

SWITCH_ENV: Final = "AGENCY_UNIFIED_TUI"

REQUIRED_EVIDENCE: Final[tuple[str, ...]] = (
    "t12_acceptance",
    "owner_breaking_changes_review",
    "production_release_gates",
)

STOP_CONDITIONS: Final[tuple[str, ...]] = (
    "wrong_identity",
    "mismatched_evidence",
    "duplicate_work",
    "broken_automation",
    "lost_draft_without_warning",
    "stalled_terminal_input",
)

ROLLBACK_STEPS: Final[tuple[str, ...]] = (
    "disable the preview switch",
    "restore the last approved package and configuration",
    "keep the server ledgers intact",
    "reconcile pending references",
    "retest before re-enabling",
)


def cutover_ready(evidence: Mapping[str, bool]) -> tuple[bool, tuple[str, ...]]:
    """Cutover is allowed only with every required item evidenced."""
    missing = tuple(name for name in REQUIRED_EVIDENCE if not evidence.get(name))
    return (not missing, missing)


def cutover(evidence: Mapping[str, bool], *, env: dict[str, str] | None = None) -> str:
    """Flip the default only when ready; otherwise refuse and change nothing."""
    ready, missing = cutover_ready(evidence)
    if not ready:
        raise PermissionError(f"cutover blocked: missing {', '.join(missing)}")
    target = os.environ if env is None else env
    target.pop(SWITCH_ENV, None)  # the temporary switch is removed at cutover
    return "unified launcher is the default for supported interactive entries"


def must_stop(observed: Iterable[str]) -> str | None:
    """Return the first stop condition seen during rollout, if any."""
    seen = set(observed)
    return next((condition for condition in STOP_CONDITIONS if condition in seen), None)


def rollback_plan(*, reason: str) -> tuple[str, ...]:
    """Ordered rollback steps; the reason is recorded, ledgers are kept."""
    if not reason.strip():
        raise ValueError("a rollback records its reason")
    return (f"reason: {reason}", *ROLLBACK_STEPS)


def safe_after_failure(failure: str, *, prior_path_safe: bool) -> str:
    """Never silently fall back to the auto-build path after auth/transport loss."""
    if failure not in ("authentication", "transport"):
        return "retry the same authorized operation"
    if prior_path_safe:
        return "no silent fallback: report the failure and let the owner decide"
    return "prior path unsafe: keep only authorized scriptable operations"
