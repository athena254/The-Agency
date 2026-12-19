"""Bounded, attributed collaboration between Forge roles, with measured quality.

A collaboration is a relay of :class:`~agency.forge.handoff.HandoffEnvelope`
messages: every hop names the sending agent, the receiving agent, the producer
and the task it serves, and carries its own limits, acceptance criteria and
artifacts. :func:`exchange_findings` validates that relay fail-closed,
including that the final recipient (the reviewer) never participated earlier -
a worker cannot approve its own release.

Quality is measured from the artifacts Forge observed for the run - changed
paths, the executed test report, the review gate - never from a worker's own
summary or score. Facts an offline run cannot establish (repetitions, pass
counts, rework, cost, human interventions) are reported as untested instead
of guessed.

Capture only: this module performs no I/O and starts no worker.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.external_agent import ExternalAgentReport
from agency.forge.handoff import HandoffEnvelope, validate_handoff

UNTESTED_OFFLINE: tuple[str, ...] = (
    "repetitions",
    "pass_counts",
    "rework",
    "cost",
    "human_interventions",
)


class QualityMeasurement(BaseModel):
    """One worker result measured from artifacts; it carries no self-reported score."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str = Field(min_length=1)
    worker: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    worker_gate: str = Field(min_length=1)
    changed_paths: tuple[str, ...] = ()
    tests_gate: str = "NOT_RUN"
    tests_returncode: int | None = None
    tests_command: tuple[str, ...] = ()
    review_gate: str = "NOT_RUN"
    handoff_task_ids: tuple[str, ...] = ()
    base_commit: str = ""
    provider: str = ""
    model: str = ""
    duration_s: float = Field(default=0.0, ge=0.0)
    evidence: tuple[str, ...] = ()
    untested: tuple[str, ...] = UNTESTED_OFFLINE
    source: Literal["artifacts"] = "artifacts"

    @property
    def first_pass_ok(self) -> bool:
        """True only when the worker gate and the executed tests both passed."""
        return self.worker_gate == "PASS" and self.tests_gate == "PASS"


def exchange_findings(messages: Iterable[HandoffEnvelope]) -> tuple[str, ...]:
    """Fail-closed findings for one attributed relay of handoffs.

    A valid exchange has at least one message, every message validates on its
    own, each hop starts where the previous one ended, and the final recipient
    never appears earlier in the relay (no self-approval). Findings are stable
    codes; per-message findings are prefixed with the message index.
    """
    chain = tuple(messages)
    if not chain:
        return ("no_messages",)
    findings: list[str] = []
    for index, message in enumerate(chain):
        result = validate_handoff(message)
        findings.extend(f"{index}:{finding}" for finding in result.findings)
    for index, (previous, current) in enumerate(pairwise(chain)):
        if previous.to != current.from_:
            findings.append(f"{index}:broken_relay")
    final = chain[-1].to
    earlier = {name for message in chain[:-1] for name in (message.from_, message.to)}
    if final in earlier:
        findings.append("self_approval")
    return tuple(dict.fromkeys(findings))


def measure_worker_quality(
    report: ExternalAgentReport,
    *,
    task_id: str,
    worker: str,
    reviewer: str,
    messages: Iterable[HandoffEnvelope] = (),
    untested: Iterable[str] = UNTESTED_OFFLINE,
) -> QualityMeasurement:
    """Measure one completed worker run from its artifacts.

    Refuses blank attribution or a worker reviewing its own release. When
    handoff *messages* are supplied they must form a valid exchange and end
    with the worker handing the patch to the reviewer; the handoff task ids
    are recorded as provenance, not inferred.
    """
    task_id, worker, reviewer = task_id.strip(), worker.strip(), reviewer.strip()
    if not task_id or not worker or not reviewer:
        raise ValueError("task_id, worker and reviewer are required")
    if worker.casefold() == reviewer.casefold():
        raise ValueError("worker cannot review its own release")

    chain = tuple(messages)
    if chain:
        findings = exchange_findings(chain)
        if findings:
            raise ValueError("invalid collaboration: " + ", ".join(findings))
        last = chain[-1]
        if last.from_.casefold() != worker.casefold() or last.to.casefold() != reviewer.casefold():
            raise ValueError("the last handoff must go from the worker to the reviewer")

    tests = report.tests
    review = report.review
    evidence = [f"external_agent_report:{report.report_id}"]
    if tests is not None:
        evidence.append(f"test_report:{tests.report_id}")
    evidence.extend(f"handoff:{message.task_id}" for message in chain)
    duration = sum(phase.duration_s for phase in report.phases)
    return QualityMeasurement(
        task_id=task_id,
        worker=worker,
        reviewer=reviewer,
        worker_gate=report.gate,
        changed_paths=report.changed_paths,
        tests_gate=tests.gate if tests is not None else "NOT_RUN",
        tests_returncode=tests.returncode if tests is not None else None,
        tests_command=tests.command if tests is not None else (),
        review_gate=review.gate if review is not None else "NOT_RUN",
        handoff_task_ids=tuple(message.task_id for message in chain),
        base_commit=report.base_commit,
        provider=report.worker_provider,
        model=report.model_applied or report.model,
        duration_s=round(max(0.0, duration), 3),
        evidence=tuple(evidence),
        untested=tuple(untested),
    )


__all__ = [
    "UNTESTED_OFFLINE",
    "QualityMeasurement",
    "exchange_findings",
    "measure_worker_quality",
]
