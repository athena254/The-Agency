"""Forge ECC gold set: immutable, human-owned tasks with deterministic grading.

The gold set is a frozen artifact: tasks are redacted at construction, ordered
by id, and cannot be changed by a run. Evaluation accepts the system-under-test
as an injected adapter and returns an immutable report; no network, no side
effects, no release authorization.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TaskVerdict = Literal["PASS", "FAIL", "ERROR"]
Gate = Literal["PASS", "FAIL"]

GOLD_SET_CAVEATS: tuple[str, ...] = (
    "human_owned_tasks_only",
    "secret_redaction_best_effort",
    "not_a_security_review",
    "no_network_calls",
    "does_not_authorize_release",
)

REDACTED = "[REDACTED]"

_FULL_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{10,}"),
)
_ASSIGNMENT_SECRET_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?key|secret|token|password|passwd|pwd)"
    r"\s*[:=]\s*[\"']?(?P<value>[^\s\"',;]{6,})"
)
_AUTOMATED_OWNER_PREFIXES: tuple[str, ...] = (
    "agent:",
    "bot:",
    "ci:",
    "forge:",
    "service-",
)


def redact_secrets(text: str) -> str:
    """Deterministically mask common secret shapes in untrusted text."""
    redacted = text
    for pattern in _FULL_SECRET_PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)

    def _mask(match: re.Match[str]) -> str:
        value = match.group("value")
        return match.group(0).replace(value, REDACTED, 1)

    return _ASSIGNMENT_SECRET_PATTERN.sub(_mask, redacted)


class GoldTask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=20_000)
    expected: str = Field(max_length=20_000)

    @field_validator("prompt", "expected", mode="after")
    @classmethod
    def _redact(cls, value: str) -> str:
        return redact_secrets(value)


class GoldSet(BaseModel):
    """Frozen, human-owned, canonically ordered list of grading tasks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    set_id: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    tasks: tuple[GoldTask, ...] = Field(min_length=1)
    version: int = Field(default=1, ge=1)

    @field_validator("owner", mode="after")
    @classmethod
    def _human_owner(cls, value: str) -> str:
        lowered = value.strip().lower()
        if any(lowered.startswith(prefix) for prefix in _AUTOMATED_OWNER_PREFIXES):
            raise ValueError("gold set owner must be a human identity")
        return value

    @field_validator("tasks", mode="after")
    @classmethod
    def _canonical_tasks(cls, tasks: tuple[GoldTask, ...]) -> tuple[GoldTask, ...]:
        ids = [task.task_id for task in tasks]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate task_id in gold set")
        return tuple(sorted(tasks, key=lambda task: task.task_id))


class TaskResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    verdict: TaskVerdict
    observed: str = ""


class GoldSetReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    set_id: str = Field(min_length=1)
    set_version: int = Field(ge=1)
    gate: Gate
    results: tuple[TaskResult, ...] = ()
    caveats: tuple[str, ...] = GOLD_SET_CAVEATS
    note: str = "Bounded gold-set grading; redaction is best effort; no release authorization."


RunAdapter = Callable[[str], str] | Mapping[str, str]


def evaluate_gold_set(
    gold_set: GoldSet,
    run: RunAdapter,
    max_output_chars: int = 20_000,
) -> GoldSetReport:
    """Grade every task with the injected adapter and return a deterministic report."""
    if max_output_chars < 1:
        raise ValueError("max_output_chars must be positive")

    results: list[TaskResult] = []
    for task in gold_set.tasks:
        observed = ""
        verdict: TaskVerdict = "ERROR"
        try:
            raw = run(task.prompt) if callable(run) else run.get(task.prompt, "")
            if not isinstance(raw, str):
                raise TypeError("run adapter must return a string")
            observed = redact_secrets(raw)[:max_output_chars]
            verdict = "PASS" if observed.strip() == task.expected.strip() else "FAIL"
        except Exception:  # noqa: BLE001 - any adapter failure is an ERROR verdict
            observed = ""
            verdict = "ERROR"
        results.append(TaskResult(task_id=task.task_id, verdict=verdict, observed=observed))

    gate: Gate = "PASS" if all(result.verdict == "PASS" for result in results) else "FAIL"
    return GoldSetReport(
        set_id=gold_set.set_id,
        set_version=gold_set.version,
        gate=gate,
        results=tuple(results),
    )


# --------------------------------------------------------------------------- #
# X23: compare two versions under identical budgets
# --------------------------------------------------------------------------- #
class ComparisonBudget(BaseModel):
    """The identical budget both versions run under (one existing knob)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_output_chars: int = Field(default=20_000, ge=1)
    max_cost_usd: float = Field(default=0.0, ge=0)


class ModelComparison(BaseModel):
    """Baseline vs candidate on the SAME owner-curated cases.

    `approved` requires a named human: a recommendation alone promotes
    nothing. Canary failures are reported separately from ordinary regressions.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: GoldSetReport
    candidate: GoldSetReport
    canary_task_ids: tuple[str, ...] = ()
    canary_failed: tuple[str, ...] = ()
    canary_passed: tuple[str, ...] = ()
    regression: bool = False
    cost_win: bool = False
    verdict: str = "REJECTED"
    reasons: tuple[str, ...] = ()
    quality_coverage: str = "unknown"
    cost_coverage: str = "unknown"
    approved_by: str = ""

    @property
    def approved(self) -> bool:
        from agency.forge.ci_feedback import is_valid_approver

        return bool(self.approved_by) and is_valid_approver(self.approved_by)


def compare_model_versions(
    gold_set: GoldSet,
    *,
    baseline: RunAdapter,
    candidate: RunAdapter,
    baseline_cost_usd: float = 0.0,
    candidate_cost_usd: float = 0.0,
    canary_task_ids: tuple[str, ...] = (),
    budget: ComparisonBudget | None = None,
    approved_by: str = "",
) -> ModelComparison:
    """Compare two versions on the same cases under identical budgets.

    The owner-curated gold set (with its answers) stays here: an adapter only
    receives each task's prompt, never the expected answer. A deliberately
    wrong canary must FAIL by design - its failure is reported separately and
    is never an ordinary regression, while a canary that unexpectedly PASSES
    rejects the candidate (a correct worker cannot produce the wrong answer).
    A lower cost never overrides lost correctness.
    """
    effective = budget or ComparisonBudget()
    base_report = evaluate_gold_set(gold_set, baseline, max_output_chars=effective.max_output_chars)
    cand_report = evaluate_gold_set(
        gold_set, candidate, max_output_chars=effective.max_output_chars
    )
    canaries = tuple(str(item) for item in canary_task_ids)
    base_failed = {r.task_id for r in base_report.results if r.verdict != "PASS"}
    cand_failed = {r.task_id for r in cand_report.results if r.verdict != "PASS"}
    canary_failed = tuple(sorted(cand_failed & set(canaries)))
    canary_passed = tuple(sorted(t for t in canaries if t not in cand_failed))
    ordinary_failed = cand_failed - set(canaries)
    regression = bool(ordinary_failed - base_failed)
    cost_win = float(candidate_cost_usd) < float(baseline_cost_usd)
    reasons: list[str] = []
    if regression:
        reasons.append("regression")
    if ordinary_failed:
        reasons.append(f"candidate_failed:{len(ordinary_failed)}")
    if canary_passed:
        reasons.append("canary_passed_unexpectedly")
    if cost_win and (regression or ordinary_failed):
        reasons.append("cost_win_loses_correctness")
    errored = any(r.verdict == "ERROR" for r in (*base_report.results, *cand_report.results))
    quality = "complete" if not errored else "partial"
    if baseline_cost_usd > 0 and candidate_cost_usd > 0:
        cost_coverage = "complete"
    elif baseline_cost_usd > 0 or candidate_cost_usd > 0:
        cost_coverage = "partial"
    else:
        cost_coverage = "unknown"
    return ModelComparison(
        baseline=base_report,
        candidate=cand_report,
        canary_task_ids=canaries,
        canary_failed=canary_failed,
        canary_passed=canary_passed,
        regression=regression,
        cost_win=cost_win,
        verdict="ACCEPTED" if not reasons else "REJECTED",
        reasons=tuple(reasons),
        quality_coverage=quality,
        cost_coverage=cost_coverage,
        approved_by=str(approved_by or "").strip(),
    )
