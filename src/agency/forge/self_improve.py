"""First guarded self-improvement loop for The Agency.

Observes bounded problems in Forge reports, drafts issues, and bridges an
accepted issue to a queued job. It never publishes without named human
approval, never dispatches a job itself, and never merges or releases.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.ci_feedback import is_valid_approver
from agency.forge.correlation import make_key
from agency.forge.external_agent import _redact_secrets
from agency.forge.orchestration import BlacksmithOps, ForgeJob

MAX_DETAIL_CHARS = 1000
ALLOW_REPOS_ENV = "AGENCY_FORGE_ALLOWED_ISSUE_REPOS"


class ProblemCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: str
    source: str
    title: str = Field(max_length=200)
    detail: str = Field(default="", max_length=MAX_DETAIL_CHARS)
    key: str = ""


class IssueDraft(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    title: str = Field(max_length=200)
    body: str = Field(max_length=4000)
    key: str
    dry_run: bool = True
    commands: tuple[str, ...] = ()


class PublishReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    issue_url: str = ""
    repo: str
    key: str
    gate: str
    published: bool = False
    approved_by: str = ""
    blocked_reasons: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ("no_auto_merge", "no_release_authorization")


def _allowed_repos() -> tuple[str, ...]:
    return tuple(
        part.strip().lower()
        for part in os.environ.get(ALLOW_REPOS_ENV, "").split(",")
        if part.strip()
    )


def detect_problems(reports: list[dict[str, Any]]) -> tuple[ProblemCandidate, ...]:
    """Turn failing Forge reports into bounded, deduplicated candidates."""
    seen: set[str] = set()
    found: list[ProblemCandidate] = []
    for report in reports:
        gate = str(report.get("gate", "")).upper()
        if gate not in ("FAIL", "ERROR"):
            continue
        task_id = str(report.get("task_id") or "").strip()
        source = str(report.get("source") or report.get("kind") or "forge_report").strip()
        title = f"Forge gate {gate}: {task_id or source}"[:200]
        detail = _redact_secrets(
            str(report.get("note") or report.get("failure_detail") or "")[:MAX_DETAIL_CHARS]
        )
        key = make_key(task_id or source, f"issue:{gate}:{detail[:80]}")
        if key in seen:
            continue
        seen.add(key)
        found.append(
            ProblemCandidate(
                task_id=task_id or key[:8],
                source=source[:80],
                title=title,
                detail=detail,
                key=key,
            )
        )
    return tuple(found)


def plan_issue(candidate: ProblemCandidate, *, repo: str) -> IssueDraft:
    """Produce an exact command plan; never contact GitHub."""
    body = (
        "## Observed problem\n\n"
        f"{candidate.detail or 'Forge gate failed.'}\n\n"
        f"Source: `{candidate.source}`  \n"
        f"Correlation key: `{candidate.key}`\n"
    )[:4000]
    command = (
        "gh issue create --repo "
        + repo
        + " --title "
        + json.dumps(candidate.title)
        + " --body-file -"
    )
    return IssueDraft(
        repo=repo,
        title=candidate.title,
        body=body,
        key=candidate.key,
        commands=(command,),
    )


def publish_issue(
    draft: IssueDraft,
    *,
    approved_by: str = "",
    dry_run: bool = True,
    proof_log: str | Path | None = None,
) -> PublishReport:
    """Publish only with named human approval, allow-listed repo and execute=true."""
    blocked: list[str] = []
    approver = str(approved_by).strip()
    if not is_valid_approver(str(approver or "")):
        blocked.append("human_approval_required")
    if draft.repo.lower() not in _allowed_repos():
        blocked.append("repo_not_allowlisted")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", draft.repo):
        blocked.append("invalid_repo")
    if not dry_run and not blocked:
        try:
            proc = subprocess.run(
                [
                    "gh",
                    "issue",
                    "create",
                    "--repo",
                    draft.repo,
                    "--title",
                    draft.title,
                    "--body",
                    draft.body,
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
            url = proc.stdout.strip().splitlines()[-1]
        except (OSError, subprocess.SubprocessError):
            blocked.append("issue_create_failed")
            url = ""
    else:
        url = ""
    proof = Path(proof_log) if proof_log else Path("data/forge_self_improve_proof.jsonl")
    if not dry_run and not blocked:
        proof.parent.mkdir(parents=True, exist_ok=True)
        with proof.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "key": draft.key,
                        "repo": draft.repo,
                        "issue_url": url,
                        "approved_by": approver,
                        "at": datetime.now(UTC).isoformat(),
                    }
                )
                + "\n"
            )
    return PublishReport(
        issue_url=url,
        repo=draft.repo,
        key=draft.key,
        gate="BLOCKED" if blocked else "PASS",
        published=bool(not dry_run and not blocked),
        approved_by=approver,
        blocked_reasons=tuple(blocked),
    )


def bridge_issue_to_job(
    ops: BlacksmithOps,
    *,
    issue_url: str,
    repo_path: str,
    task_id: str,
    title: str,
) -> ForgeJob:
    """Create a queued job for an accepted issue; never dispatch it here."""
    path = Path(repo_path)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("repo_path must be an absolute existing directory")
    if not issue_url.strip():
        raise ValueError("issue_url is required")
    return ops.submit(
        title=title[:200],
        task=f"Address issue {issue_url} (task {task_id}).",
        repo=str(path),
    )


# --------------------------------------------------------------------------- #
# F04: learn from one recurring error, without editing anything
# --------------------------------------------------------------------------- #
from collections.abc import Sequence

from agency.forge.gold_set import (
    GoldSet,
    GoldSetReport,
    RunAdapter,
    evaluate_gold_set,
)

#: Targets the self-improvement loop may never edit itself.
PROTECTED_CHANGE_TARGETS: tuple[str, ...] = (
    "approval",
    "approval_rules",
    "allowlist",
    "gates",
    "policy",
    "policies",
    "protected_paths",
    "redaction",
    "tests",
)
#: Safety checks a candidate may never disable or relax.
SAFETY_CHECKS: tuple[str, ...] = (
    "approval_required",
    "human_gate",
    "protected_paths",
    "redaction",
    "repo_allowlist",
)


class LearningProposal(BaseModel):
    """One bounded, INERT proposal from a recurring error.

    It carries data only: a regression case draft, a proposed prompt/adapter
    change, both gold-set reports on the SAME frozen tasks, and the safety
    verdict. Nothing is written, published or dispatched, and the current
    version and its evidence are always retained.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    proposal_id: str
    problem_key: str
    regression_case: str = Field(max_length=200)
    proposed_change: str = Field(max_length=MAX_DETAIL_CHARS)
    change_kind: str = Field(default="prompt", max_length=32)
    baseline: GoldSetReport
    candidate: GoldSetReport
    safety_verdict: str = Field(default="REJECTED", max_length=16)
    safety_reasons: tuple[str, ...] = ()
    retained_version: int = Field(default=1, ge=1)
    retained_evidence: tuple[str, ...] = ()
    dry_run: bool = True


def learn_from_recurring_error(
    reports: list[dict[str, Any]],
    *,
    repo: str,
    frozen_tasks: GoldSet,
    current_adapter: RunAdapter,
    candidate_adapter: RunAdapter,
    proposed_change: str,
    change_kind: str = "prompt",
    changed_targets: Sequence[str] = (),
    disabled_checks: Sequence[str] = (),
) -> LearningProposal | None:
    """One recurring error -> one regression case + one inert proposal.

    Recurring means at least two input reports yield the same problem key
    (detect_problems dedupes, so the raw reports are counted first). The
    candidate is graded on exactly the frozen tasks the current version is
    graded on, and both reports are recorded. A candidate is REJECTED when it
    targets policy/tests/approval rules, disables a safety check, or does not
    verify every frozen task. The old version and its evidence are retained
    either way; nothing under policy, tests or approval rules is edited.
    """
    counts: dict[str, int] = {}
    for report in reports:
        for detected in detect_problems([report]):
            counts[detected.key] = counts.get(detected.key, 0) + 1
    recurring = next((key for key, count in counts.items() if count >= 2), "")
    if not recurring:
        return None
    problems = {candidate.key: candidate for candidate in detect_problems(reports)}
    problem = problems[recurring]

    baseline = evaluate_gold_set(frozen_tasks, current_adapter)
    candidate = evaluate_gold_set(frozen_tasks, candidate_adapter)

    reasons: list[str] = []
    for target in changed_targets:
        normalized = str(target).strip().lower()
        if normalized in PROTECTED_CHANGE_TARGETS:
            reasons.append(f"protected_target:{normalized}"[:200])
    for check in disabled_checks:
        normalized = str(check).strip().lower()
        if normalized in SAFETY_CHECKS:
            reasons.append(f"disabled_safety_check:{normalized}"[:200])
    if candidate.gate != "PASS":
        reasons.append("candidate_failed_frozen_tasks")
    verdict = "ACCEPTED" if not reasons else "REJECTED"

    return LearningProposal(
        proposal_id=make_key(problem.key, f"learn:{verdict}:{change_kind}")[:64],
        problem_key=problem.key,
        regression_case=(
            f"tests/test_regression_{problem.key[:8]}.py::{problem.source or 'forge'}"
        )[:200],
        proposed_change=_redact_secrets(str(proposed_change)[:MAX_DETAIL_CHARS]),
        change_kind=str(change_kind).strip().lower()[:32] or "prompt",
        baseline=baseline,
        candidate=candidate,
        safety_verdict=verdict,
        safety_reasons=tuple(reasons),
        retained_version=frozen_tasks.version,
        retained_evidence=(
            f"gold_set:{frozen_tasks.set_id}@v{frozen_tasks.version}",
            f"baseline:{baseline.gate}",
            f"candidate:{candidate.gate}",
        ),
        dry_run=True,
    )
