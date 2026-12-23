"""Adapt an approved CI-failure bridge into issue drafts without breaking keys.

`bridge_failures` returns ActionProposal objects; `plan_issue` takes a
ProblemCandidate. They are parallel chains, not adjacent stages. This module
maps between them using the candidate key already derived by `make_key`, so
replay dedupes across both halves.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.ci_feedback import CandidateJob, is_valid_approver, redact_secrets
from agency.forge.improvement_bridge import BridgeReport
from agency.forge.self_improve import IssueDraft, ProblemCandidate, plan_issue


def adapt_proposals(
    bridge: BridgeReport,
    candidates: Sequence[CandidateJob],
    *,
    repo: str,
    approver: str,
) -> tuple[IssueDraft, ...]:
    """Return issue drafts for approved proposals, or fail closed."""
    if not is_valid_approver(approver):
        raise ValueError("named_approver_required")
    by_key: Mapping[str, CandidateJob] = {c.key: c for c in candidates}
    drafts: list[IssueDraft] = []
    for proposal in bridge.proposals:
        candidate = by_key.get(proposal.candidate_key)
        if candidate is None:
            raise ValueError("candidate_not_found_for_proposal")
        problem = ProblemCandidate(
            task_id=candidate.task_id,
            source=candidate.source,
            title=proposal.title,
            detail=candidate.task,
            key=proposal.candidate_key,
        )
        drafts.append(plan_issue(problem, repo=repo))
    return tuple(drafts)


# --------------------------------------------------------------------------- #
# Grouped proposals: one ranked item per (repository, category, area)
# --------------------------------------------------------------------------- #
import hashlib
from dataclasses import dataclass

MAX_EVIDENCE_IDS = 20


@dataclass(frozen=True)
class GroupedProposal:
    """One grouped maintenance proposal. Never published or dispatched here.

    Grouping key: (repository, category, affected area), where category is the
    failure source class (pytest, ruff, ci, ...) and area is the sorted test
    paths, or "unspecified" when none were reported. `count` counts the
    distinct candidate keys in the group - identical events already collapse
    upstream by their stable key. The summary is bounded and carries no raw
    log; `evidence_ids` are those correlation keys.
    """

    group_key: str
    repo: str
    category: str
    area: str
    count: int
    evidence_ids: tuple[str, ...]
    proposed_test: str
    owner: str
    summary: str
    dry_run: bool = True


def _area_of(candidate: CandidateJob) -> str:
    paths = sorted({str(p).replace(chr(92), "/") for p in candidate.test_paths if str(p).strip()})
    return ",".join(paths)[:200] if paths else "unspecified"


def group_proposals(
    bridge: BridgeReport,
    candidates: Sequence[CandidateJob],
    *,
    repo: str,
    approver: str,
) -> tuple[GroupedProposal, ...]:
    """Group approved proposals by (repository, category, area); no side effects."""
    if not is_valid_approver(approver):
        raise ValueError("named_approver_required")
    by_key: Mapping[str, CandidateJob] = {c.key: c for c in candidates}
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for proposal in bridge.proposals:
        candidate = by_key.get(proposal.candidate_key)
        if candidate is None:
            raise ValueError("candidate_not_found_for_proposal")
        category = str(candidate.source).strip().lower()[:64] or "ci"
        key = (repo, category, _area_of(candidate))
        evidence = grouped.setdefault(key, [])
        if proposal.candidate_key not in evidence:
            evidence.append(proposal.candidate_key)
    owner = repo.split("/", 1)[0] if "/" in repo else approver
    proposals: list[GroupedProposal] = []
    for (group_repo, category, area), evidence in sorted(grouped.items()):
        proposed_test = f"python -m pytest {area}" if area != "unspecified" else "python -m pytest"
        proposals.append(
            GroupedProposal(
                group_key=hashlib.sha256(f"{group_repo}|{category}|{area}".encode()).hexdigest()[
                    :32
                ],
                repo=group_repo,
                category=category,
                area=area,
                count=len(evidence),
                evidence_ids=tuple(evidence[:MAX_EVIDENCE_IDS]),
                proposed_test=proposed_test[:200],
                owner=owner[:64],
                summary=f"{len(evidence)} failure(s) in {area} ({category})"[:200],
            )
        )
    return tuple(proposals)


__all__ = ["GroupedProposal", "adapt_proposals", "group_proposals"]


# --------------------------------------------------------------------------- #
# X22: one maintenance request end to end (composes, never dispatches)
# --------------------------------------------------------------------------- #
#: Checks each defect kind requires before its fix counts. UI work needs a
#: visual check; there is no visual-check tooling here, so it is a requirement,
#: not a claim that it ran.
DEFECT_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "dependency_upgrade": ("tests", "documentation"),
    "docs_mismatch": ("tests", "documentation"),
    "ui_defect": ("tests", "documentation", "visual_check"),
}


class MaintenanceTicket(BaseModel):
    """One local maintenance cause and everything observed about it.

    The cause key is the identity. A recurrence with NEW evidence reopens the
    SAME ticket (evidence extended, never a duplicate); a resolving
    observation closes it and drafts a bounded lesson. Nothing is sent
    externally by these helpers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause_key: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="ci_failure", max_length=64)
    signal: str = Field(default="", max_length=400)
    evidence: tuple[str, ...] = Field(default=(), max_length=20)
    required_checks: tuple[str, ...] = ()
    state: str = Field(default="open", max_length=16)
    attempts: int = Field(default=0, ge=0)
    lesson: str = Field(default="", max_length=400)


def ticket_for(kind: str, *, cause_key: str, signal: str = "") -> MaintenanceTicket:
    """Build a ticket for a defect kind with its required checks."""
    normalized = str(kind).strip().lower()
    checks = DEFECT_REQUIREMENTS.get(normalized, ("tests",))
    return MaintenanceTicket(
        cause_key=str(cause_key)[:64],
        kind=normalized or "ci_failure",
        signal=redact_secrets(signal)[:400],
        required_checks=checks,
    )


def next_observation(
    ticket: MaintenanceTicket, *, observation: str, resolved: bool, fix: str = ""
) -> MaintenanceTicket:
    """Fold the next observation into the ticket: resolve or reopen the same cause.

    `resolved=True` closes it and drafts a lesson. Otherwise the observation
    is appended as new evidence on the SAME cause (state `reopened`) - never
    a silent suppression and never a second ticket.
    """
    note = redact_secrets(str(observation))[:200]
    if resolved:
        return ticket.model_copy(
            update={
                "state": "resolved",
                "lesson": draft_lesson(ticket, fix=fix)[:400],
            }
        )
    evidence = tuple(dict.fromkeys((*ticket.evidence, note)))[:20]
    return ticket.model_copy(
        update={"state": "reopened", "evidence": evidence, "attempts": ticket.attempts + 1}
    )


def draft_lesson(ticket: MaintenanceTicket, *, fix: str = "") -> str:
    """Reusable, bounded lesson after a verified fix."""
    summary = f"{ticket.kind}: {ticket.signal or ticket.cause_key}"
    if fix:
        summary = f"{summary} -> {redact_secrets(str(fix))[:200]}"
    if ticket.attempts:
        summary = f"{summary} (after {ticket.attempts} reopen(s))"
    return summary[:400]
