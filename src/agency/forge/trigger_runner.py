"""Supervised trigger evaluation for generate-only schedule bundles.

This module never installs a host scheduler, starts a process, dispatches a
job or edits the bundle. It only decides whether an occurrence is due under a
named owner, a kill switch and backpressure.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.ci_feedback import is_valid_approver

_CRON = re.compile(r"^\s*\*/(\d+)\s+\*\s+\*\s+\*\s+\*\s+(.+?)\s*$")
_ON_CALENDAR = re.compile(r"^\s*OnCalendar=\*/(\d+)\s+\*\s+\*\s+\*\s+\*\s*$", re.MULTILINE)
MAX_MINUTES = 60 * 24 * 7


class TriggerDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(max_length=200)
    action: str = Field(max_length=32)
    reason: str = Field(max_length=200)
    owner: str = Field(max_length=200)
    at: datetime


def _parse_bundle(bundle_text: str) -> tuple[str, int]:
    """Return (stable key, interval minutes) or ("", 0) when unparsed."""
    for line in bundle_text.splitlines():
        match = _CRON.match(line)
        if match is None:
            continue
        minutes = int(match.group(1))
        command = match.group(2).strip()
        if 0 < minutes <= MAX_MINUTES and command:
            key = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
            return key, minutes
    match = _ON_CALENDAR.search(bundle_text)
    if match is not None:
        minutes = int(match.group(1))
        if 0 < minutes <= MAX_MINUTES:
            key = hashlib.sha256(bundle_text.encode("utf-8")).hexdigest()[:16]
            return key, minutes
    return "", 0


def evaluate_trigger(
    bundle_text: str,
    *,
    owner: str,
    kill_switch: Path | None = None,
    active_jobs: int = 0,
    max_concurrency: int = 4,
    now: datetime | None = None,
    state: Mapping[str, str] | None = None,
) -> TriggerDecision:
    """Decide DISPATCH/HOLD/KILL from a generate-only schedule bundle."""
    moment = now or datetime.now(UTC)
    named = str(owner).strip()[:200]
    if not is_valid_approver(named):
        return TriggerDecision(
            key="", action="HOLD", reason="named_owner_required", owner=named, at=moment
        )
    if kill_switch is not None and Path(kill_switch).exists():
        return TriggerDecision(
            key="", action="KILL", reason="kill_switch_present", owner=named, at=moment
        )
    if not str(bundle_text).strip():
        return TriggerDecision(
            key="", action="HOLD", reason="empty_schedule", owner=named, at=moment
        )
    key, minutes = _parse_bundle(str(bundle_text))
    if not key or not minutes:
        return TriggerDecision(
            key="", action="HOLD", reason="unparsed_schedule", owner=named, at=moment
        )
    if active_jobs >= max(1, max_concurrency):
        return TriggerDecision(
            key=key, action="HOLD", reason="backpressure", owner=named, at=moment
        )
    last = (state or {}).get(key, "")
    if not last:
        return TriggerDecision(key=key, action="DISPATCH", reason="due", owner=named, at=moment)
    try:
        previous = datetime.fromisoformat(last)
    except ValueError:
        return TriggerDecision(
            key=key, action="HOLD", reason="invalid_state", owner=named, at=moment
        )
    elapsed = (moment - previous).total_seconds()
    if elapsed >= minutes * 60:
        return TriggerDecision(key=key, action="DISPATCH", reason="due", owner=named, at=moment)
    return TriggerDecision(key=key, action="HOLD", reason="not_due", owner=named, at=moment)


__all__ = ["TriggerDecision", "evaluate_trigger"]
