"""Striker work orders: the structured task contract for forge workers.

A striker (external coding agent) receives one rendered document instead of a
bare task string. The order carries the four Agency work rules (KISS, YAGNI,
Unix-style modularity, research -> draft plan -> final plan -> execute), the
job's boundaries (protected paths, isolation), verbatim acceptance criteria,
the exact test command, and the honest-failure contract. Pure rendering: no
LLM, no subprocess, no I/O.

Retry feedback: the caller passes the previous attempt's bounded, redacted
failure tail; the renderer includes it as a RETRY NOTE only when present.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal, cast

from pydantic import BaseModel, Field, field_validator

from agency.forge.agent_skills import skill_for
from agency.forge.apprentice_policy import (
    PromotionEvidence,
    render_apprentice_policy,
)
from agency.forge.assignment_policy import APPROVED_FORGE_ROLES
from agency.forge.external_agent import _redact_secrets
from agency.forge.handoff import make_handoff, validate_handoff
from agency.forge.protected_paths import protected_paths

MAX_TASK_CHARS = 8000
MAX_MAP_CONTEXT_CHARS = 800
MAX_ORDER_ITEMS = 50
MAX_ORDER_ITEM_CHARS = 200
MAX_PUBLIC_EXAMPLE_CHARS = 500
MAX_WORK_ORDER_CHARS = 24_000
_TRUNCATION_MARK = "\n...[truncated]..."
_REDACTED = "[redacted]"
#: Private answers are never rendered: anything pointing at the holdout (or
#: marked as a private answer / hidden test) is replaced wholesale, because a
#: partial mask could leave the answer readable.
_PRIVATE_MARKER_RE = re.compile(
    r"(?i)\bholdout\b|\.factory[\\/]+holdout|\bprivate answer\b|\bhidden test\b"
)

BoundedItem = Annotated[str, Field(max_length=MAX_ORDER_ITEM_CHARS)]
BoundedExample = Annotated[str, Field(max_length=MAX_PUBLIC_EXAMPLE_CHARS)]


def _redact(text: str) -> str:
    """One redaction path: reused credential patterns plus private-answer markers."""
    cleaned = _redact_secrets(text)
    if _PRIVATE_MARKER_RE.search(cleaned):
        return _REDACTED
    return cleaned


_WORK_RULES = (
    "WORK RULES (Agency global rules — binding):\n"
    "1. KISS: the smallest change that fully solves the task wins.\n"
    "2. YAGNI: build only what is needed now; defer the rest.\n"
    "3. Modular and reusable (Unix philosophy): solve a problem once and reuse the\n"
    "   solution everywhere it fits; small pieces, one job each, no copy-paste forks.\n"
    "4. Research first, then draft a plan, refine it into a final plan, then execute\n"
    "   only the final plan. No edits before the final plan."
)


class WorkOrder(BaseModel):
    """One striker job, frozen; rendering is deterministic."""

    model_config = {"frozen": True, "extra": "forbid"}

    title: str = Field(min_length=1, max_length=200)
    task: str = Field(min_length=1, max_length=MAX_TASK_CHARS)
    repo: str = Field(min_length=1)
    #: Durable job identity for correlation; the display title is never the
    #: sole replay key. Defaulted so old callers and rows keep validating.
    job_id: str = Field(default="", max_length=64)
    acceptance: tuple[str, ...] = ()
    test_paths: tuple[str, ...] = ()
    test_command: str = ""
    attempt: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1)
    failure_tail: str = ""
    role: str = "striker"
    plan_required: bool = False
    plan_path: str = "PLAN.md"
    spec_ref: str = Field(default="", max_length=400)
    # Authorized acceptance: defaults keep legacy orders and old rows unchanged.
    scope: str = "docs"
    acceptance_ids: tuple[str, ...] = ()
    adapter_sha256: str = ""
    contract_sha256: str = ""
    # Apprentice-policy inputs; defaults keep existing striker orders unchanged.
    job_class: str = ""
    tool_budget: int = 0
    promotion_evidence: PromotionEvidence | None = None
    regression_required: bool = False
    diff_budget_required: bool = False
    # Minimum useful context; defaults keep legacy orders and old rows unchanged.
    allowed_files: tuple[BoundedItem, ...] = Field(default=(), max_length=MAX_ORDER_ITEMS)
    public_examples: tuple[BoundedExample, ...] = Field(default=(), max_length=MAX_ORDER_ITEMS)
    forbidden_changes: tuple[BoundedItem, ...] = Field(default=(), max_length=MAX_ORDER_ITEMS)

    @field_validator("repo")
    @classmethod
    def _repo_absolute(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("repo must be an absolute path (isolation rule)")
        return value

    @field_validator("role")
    @classmethod
    def _approved_role(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in APPROVED_FORGE_ROLES:
            raise ValueError(f"unknown forge role {value!r}")
        return normalized


def render_work_order(order: WorkOrder, *, map_context: str = "") -> str:
    """Render the work order document for one striker dispatch.

    ``map_context`` is an optional, already-bounded summary from Forge's private
    repository map. Empty (the default) keeps every legacy rendering unchanged.
    """
    title = _redact(order.title)
    task = _redact(order.task)
    map_block = _redact(map_context.strip())[:MAX_MAP_CONTEXT_CHARS] if map_context else ""
    lines: list[str] = [
        "# STRIKER WORK ORDER",
        "",
        "OBJECTIVE:",
        f"- {title}: {task}",
        "",
        "CONTEXT:",
        f"- repo: {order.repo}",
        "- You work only inside the isolated worktree the dispatcher gives you.",
        "",
    ]
    if order.adapter_sha256:
        lines.append(f"- approved adapter sha256: {order.adapter_sha256}")
    if map_block:
        lines += ["REPOSITORY MAP (preparation context; not a gate result):"]
        lines += [f"- {line}" for line in map_block.splitlines() if line.strip()]
        lines.append("")
    if order.spec_ref:
        lines += [
            "SPEC (hard):",
            f"- approved spec: {order.spec_ref}",
            f"- coverage recipe: {order.spec_ref.rstrip('/')}/coverage.md",
            "- Held-out tests live in .factory/holdout/ and are never shown to you.",
            "",
        ]
    lines += [
        "BOUNDARIES (hard):",
        "- Never touch protected paths: " + ", ".join(protected_paths()),
        (
            "- Also enforced (fail-closed): CI configs (.github/workflows, .gitlab-ci.yml, ...),"
            " agent/skill/hook control surfaces (.claude, .zcode, .mcp.json, .factory), and the"
            " repo-root governance files (AGENTS.md, CLAUDE.md, GEMINI.md, MISSION.md)."
        ),
        "- Change nothing outside this worktree; do not modify sibling repos.",
        "- No network installs, no subprocess use, no edits to CI or gates.",
        "",
    ]
    if order.allowed_files:
        lines += ["ALLOWED FILES (hard):"]
        lines += [f"- {_redact(item)}" for item in order.allowed_files]
        lines.append("")
    if order.forbidden_changes:
        # Job-specific refusals are added to the repo-wide boundaries above.
        lines += ["FORBIDDEN CHANGES (job-specific, hard):"]
        lines += [f"- {_redact(item)}" for item in order.forbidden_changes]
        lines.append("")
    lines += [_WORK_RULES, ""]
    acceptance = tuple(_redact(item) for item in order.acceptance)
    if acceptance:
        lines += ["ACCEPTANCE (each item must hold verbatim):"]
        lines += [f"- {item}" for item in acceptance]
        lines.append("")
    if order.public_examples:
        lines += ["PUBLIC EXAMPLES (bounded; behavior the public checks cover):"]
        lines += [f"- {_redact(item)}" for item in order.public_examples]
        lines.append("")
    if order.contract_sha256:
        lines += [
            "AUTHORIZED ACCEPTANCE (hard):",
            f"- scope: {order.scope}",
            f"- contract sha256: {order.contract_sha256}",
            "- acceptance ids: " + (", ".join(order.acceptance_ids) or "none"),
            "",
        ]
    test_command = _redact(order.test_command)
    test_paths = tuple(_redact(path) for path in order.test_paths)
    lines += [
        "TESTS:",
        (f"- run: {test_command}" if test_command else "- run the repo's standard test command"),
        (
            "- test paths: " + ", ".join(test_paths)
            if test_paths
            else "- test paths: none specified"
        ),
        "",
        "DELIVERABLE:",
        "- Split large writes into small edits. Verify each resulting file before finishing.",
        "- Leave the changed files in the worktree; list every path you touched.",
        "- Run the tests and report the real result.",
        "",
        "ON_FAILURE:",
        "- If blocked or a test will not pass, stop and return the exact error output.",
        "- Never claim a test or check you did not run; never fabricate success.",
    ]
    skill = skill_for(order.role)
    if skill:
        lines += ["", skill.rstrip()]
    policy = render_apprentice_policy(
        order.role,
        order.job_class,
        order.tool_budget,
        order.promotion_evidence,
    )
    if policy:
        lines += ["", policy]
    if order.plan_required:
        lines += [
            "",
            "PLAN GATE (hard):",
            f"- Write `{order.plan_path}` before editing any code.",
            "- Required headings: Goal, Approach, Files, Tests, Risks.",
            "- Forge refuses the result if that file is missing or incomplete.",
        ]
    identity = (order.job_id.strip() or order.title)[:24]
    envelope = make_handoff(
        task_id=f"{identity}-{order.attempt}",
        from_="orchestrator",
        to=order.role,
        spec_ref=order.spec_ref or order.repo,
        producer="blacksmith",
        parent_id=None,
        risk_class=cast(
            Literal["low", "medium", "high"],
            {"trivial": "low", "standard": "medium", "risky": "high"}.get(
                order.job_class, "medium"
            ),
        ),
        acceptance=order.acceptance or ("run the named tests", "report the real result"),
        artifacts=order.test_paths or ("changed files",),
        budget={"tools": order.tool_budget} if order.tool_budget else {},
        evidence=("work_order",),
        status="draft",
    )
    validation = validate_handoff(envelope)
    if validation.ok:
        lines += [
            "",
            "HANDOFF ENVELOPE:",
            f"- task_id: {envelope.task_id}",
            f"- from: {envelope.from_} -> to: {envelope.to}",
            f"- risk_class: {envelope.risk_class}",
            f"- spec_ref: {envelope.spec_ref}",
            "- provenance: blacksmith; status: draft",
        ]
        if order.tool_budget:
            lines.append(f"- budget: tools={order.tool_budget}")
    if order.regression_required:
        lines += [
            "",
            "REGRESSION PROOF (hard):",
            "- Capture the failing test output in REGRESSION.md before writing the fix.",
            "- Include task_id, gate, test command, non-zero return code and failure output.",
            "- Forge rejects the fix without that proof.",
        ]
    if order.diff_budget_required:
        lines += [
            "",
            "DIFF BUDGET (hard):",
            "- Keep the change small. Oversized diffs need a written waiver with a named approver.",
        ]
    if order.failure_tail:
        failure_tail = _redact(order.failure_tail)
        lines += [
            "",
            "RETRY NOTE:",
            f"- attempt {order.attempt} of {order.max_attempts}; previous attempt failed with:",
            "- " + failure_tail.strip().replace("\n", "\n- "),
        ]
    rendered = "\n".join(lines)
    if len(rendered) > MAX_WORK_ORDER_CHARS:
        rendered = rendered[: MAX_WORK_ORDER_CHARS - len(_TRUNCATION_MARK)] + _TRUNCATION_MARK
    return rendered


__all__ = [
    "MAX_MAP_CONTEXT_CHARS",
    "MAX_TASK_CHARS",
    "MAX_WORK_ORDER_CHARS",
    "WorkOrder",
    "render_work_order",
]
