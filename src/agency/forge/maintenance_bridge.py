"""Adapt an approved CI-failure bridge into issue drafts without breaking keys.

`bridge_failures` returns ActionProposal objects; `plan_issue` takes a
ProblemCandidate. They are parallel chains, not adjacent stages. This module
maps between them using the candidate key already derived by `make_key`, so
replay dedupes across both halves.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agency.forge.ci_feedback import CandidateJob, is_valid_approver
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


__all__ = ["adapt_proposals"]
