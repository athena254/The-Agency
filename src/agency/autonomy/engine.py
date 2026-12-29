"""Autonomous engine: task -> decompose -> assign/spawn -> tool gap -> proof.

Fully internal: no external input mid-run. Decomposition reuses
AgentPlanner; assignment uses router; spawn uses deterministic
rules; tool gaps go to Forge; every step appends to ProofBundle.

``run_autonomous`` plans and assigns; :func:`dispatch_assignments` is the
materialisation leg (gap #20): it turns each planner-assigned subtask into a
delegated child task through a caller-supplied delegate (the orchestrator
binds :meth:`AgencyOrchestrator.delegate_task`, so depth limits, per-child
deadlines and metering stay the existing ones), records the durable
assignment lifecycle in the A5 :class:`AssignmentJournal` when one is
supplied, and appends honest proof events. Journal errors fail closed;
delegation outcomes are never faked.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from agency.agents.planner import AgentPlanner, Subtask, SubtaskStatus
from agency.agents.registry import AgentRegistry
from agency.autonomy.assignment_journal import (
    AssignmentJournal,
    AssignmentJournalError,
    AssignmentRecord,
)
from agency.autonomy.blacksmith import activate_blacksmith
from agency.autonomy.decisions import decide
from agency.autonomy.proof import ProofBundle
from agency.autonomy.router import assign_task, score_agent
from agency.autonomy.spawner import decide_spawn
from agency.autonomy.toolforge import decide_tool_gap
from agency.factory.requested_agent import RequestedAgentRequest
from agency.factory.service import AgentFactory
from agency.forge.orchestration import BlacksmithOps
from agency.kernel.identity import IdentitySource, Role
from agency.peers.canonical import digest_json


class RunResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    plan_id: str
    assignments: list[dict[str, object]]
    spawns: list[dict[str, object]]
    tool_gaps: list[dict[str, object]]
    proof: ProofBundle
    dispatches: list[dict[str, object]] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DispatchOutcome:
    """Honest result of one delegated child task.

    ``failed`` means the child was rejected or terminally failed before/while
    executing; ``uncertain`` means a child may still be running (never
    auto-resumed). The engine maps any delegate exception to ``uncertain``
    because the child's fate is unknown from here.
    """

    status: Literal["completed", "failed", "uncertain", "expired"]
    child_task_id: str | None = None
    detail: str = ""


DEFAULT_MAX_PARALLEL = 1
"""§20 bounded parallel dispatch default: strictly sequential (pre-§20 behaviour)."""

AssignmentDelegate = Callable[[Subtask, str], Awaitable[DispatchOutcome]]
"""Materialises one engine assignment: called with ``(subtask, agent_id)``.

The orchestrator binds :meth:`AgencyOrchestrator.delegate_task` (depth-bounded,
deadline-bounded, metered); hermetic tests bind fakes. The delegate itself is
responsible for precise pre-creation vs post-creation failure mapping; the
engine treats a raising delegate as ``uncertain``.
"""


def _epoch_now() -> int:
    """Integer seconds for journal timestamps (the journal reads no clock)."""
    return int(datetime.now(UTC).timestamp())


def _journal_id(prefix: str, *parts: str) -> str:
    """Deterministic journal id (``[a-z]{2,16}_[0-9a-f]{32}``) for real ids.

    The journal only stores bounded identifiers, so engine/plan/subtask/agent
    ids are hashed into that scheme; the real ids stay in the proof bundle and
    the returned dispatch records.
    """
    digest = sha256(":".join(parts).encode("utf-8")).hexdigest()[:32]
    return f"{prefix}_{digest}"


def _bounded(text: str) -> str:
    return text[:200]


_JOURNAL_TERMINAL: Final = {
    "completed": ("COMPLETED", True),
    "failed": ("FAILED", False),
    "uncertain": ("UNCERTAIN", False),
    "expired": ("EXPIRED", False),
}


@dataclass(frozen=True, slots=True)
class GovernedSpawnRequest:
    """A typed request for a worker — never a live identity by itself.

    Autonomy may request an internal factory-issued worker, but the engine
    cannot issue one: role, owner and source must come from the governed
    Factory/Forge path. An injected requester is the only seam allowed to
    materialise the identity; without one the request is recorded and the
    subtask stays unassigned until that path runs.
    """

    subtask_id: str
    capabilities: tuple[str, ...]
    blueprint_id: str
    role: Role = Role.APPRENTICE
    owner_id: str = "autonomy"
    identity_source: IdentitySource = IdentitySource.FACTORY_BLUEPRINT

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": "governed_spawn_request",
            "subtask_id": self.subtask_id,
            "capabilities": list(self.capabilities),
            "blueprint_id": self.blueprint_id,
            "role": self.role.value,
            "owner_id": self.owner_id,
            "identity_source": self.identity_source.value,
        }


SpawnRequester = Callable[[GovernedSpawnRequest], str]
"""Hermetic injection seam: issue a worker through the governed path."""


def _spawn_agent(
    registry: AgentRegistry,
    planner: AgentPlanner,
    plan_id: str,
    subtask_id: str,
    caps: list[str],
    *,
    requester: SpawnRequester | None = None,
    specialist: RequestedAgentRequest | None = None,
) -> tuple[str, dict[str, object]]:
    """Propose a governed worker; return its id and the typed request.

    No registry write, kernel mirror or router exposure happens here. The
    generic ``spawned-*`` id is only the request's stable reference; a live
    identity exists only if ``requester`` issued it through the Factory.
    """
    if specialist is not None:
        request = GovernedSpawnRequest(
            subtask_id=subtask_id,
            capabilities=specialist.capabilities,
            blueprint_id=specialist.blueprint_id,
            role=Role.SPECIALIZED,
            owner_id=specialist.owner_id,
        )
    else:
        requested = caps or ["general"]
        request = GovernedSpawnRequest(
            subtask_id=subtask_id,
            capabilities=tuple(requested),
            blueprint_id=f"spawned-{subtask_id[:8]}-{requested[0]}",
        )
    if requester is not None:
        agent_id = requester(request)
        record = registry.get_agent(agent_id)
        if record is not None:
            agent = record.agent
            if (
                agent.role != request.role
                or agent.owner_id != request.owner_id
                or agent.identity_source != request.identity_source
                or agent.metadata.get("blueprint_id") != request.blueprint_id
            ):
                raise ValueError("issued worker does not match the governed spawn request")
            planner.assign_subtask(agent_id, subtask_id, plan_id=plan_id)
        return agent_id, request.as_dict()
    return request.blueprint_id, request.as_dict()


def run_autonomous(
    task: str,
    registry: AgentRegistry,
    planner: AgentPlanner,
    available_tools: set[str],
    required_tools: list[str] | None = None,
    budget: int = 10,
    factory: AgentFactory | None = None,
    ops: BlacksmithOps | None = None,
    tool_specs: dict[str, tuple[str, str]] | None = None,
    tool_registry: Any = None,
    spawn_requester: SpawnRequester | None = None,
    specialist: RequestedAgentRequest | None = None,
) -> RunResult:
    """Run one autonomous task: plan, assign/spawn, forge gaps, prove.

    Tool gaps are built for real through ``ops`` (BlacksmithOps) when both a
    manager and an explicit ``(code, tests)`` spec are supplied; otherwise the
    gap is recorded as ``build_blocked``. No simulated builds or publications.
    """
    proof = ProofBundle()
    graph = planner.plan(task)
    proof.append(
        "planner", "decompose", {"plan_id": graph.plan_id, "subtasks": len(graph.subtasks)}
    )
    records = registry.list_agents()
    existing_caps: set[str] = set()
    for r in records:
        for c in r.agent.capabilities:
            existing_caps.add(getattr(c, "name", str(c)))
    assignments = assign_task(graph, records)
    spawns: list[dict[str, object]] = []
    for index, a in enumerate(assignments):
        sub = graph.get(a.subtask_id)
        req = sub.required_capabilities if sub else []
        d = decide_spawn(req, existing_caps)
        if d.spawn:
            spawn_request: dict[str, object] | None = None
            if "forge" in d.capabilities and factory is not None and specialist is None:
                agent_id: str | None = activate_blacksmith(factory)
                assigned_graph = planner.get_plan(graph.plan_id)
                assigned_sub = (
                    assigned_graph.get(a.subtask_id) if assigned_graph is not None else None
                )
                if agent_id is not None and assigned_sub is not None:
                    with suppress(ValueError, KeyError):
                        planner.assign_subtask(agent_id, assigned_sub, plan_id=graph.plan_id)
            else:
                agent_id, spawn_request = _spawn_agent(
                    registry,
                    planner,
                    graph.plan_id,
                    a.subtask_id,
                    d.capabilities,
                    requester=spawn_requester,
                    specialist=specialist,
                )
            existing_caps.update(d.capabilities)
            spawns.append(
                {
                    "subtask_id": a.subtask_id,
                    "capabilities": d.capabilities,
                    "rule": d.rule_id,
                    "agent_id": agent_id,
                    "request": spawn_request,
                }
            )
            proof.append(
                "router",
                "spawn_required",
                {"subtask": a.subtask_id, "caps": d.capabilities, "agent": agent_id},
            )
        elif sub is not None and sub.assigned_agent_id is not None:
            proof.append(
                "router",
                "assign",
                {
                    "subtask": a.subtask_id,
                    "agent": sub.assigned_agent_id,
                    "score": a.score,
                },
            )
        elif a.agent_id is not None and sub is not None:
            with suppress(ValueError, KeyError):
                planner.assign_subtask(a.agent_id, sub, plan_id=graph.plan_id)
            proof.append(
                "router",
                "assign",
                {"subtask": a.subtask_id, "agent": a.agent_id, "score": a.score},
            )
        else:
            # No capable agent and no missing cap (e.g. empty registry, no
            # caps required): propose a governed generic worker.
            agent_id, spawn_request = _spawn_agent(
                registry,
                planner,
                graph.plan_id,
                a.subtask_id,
                ["general"],
                requester=spawn_requester,
                specialist=specialist,
            )
            spawns.append(
                {
                    "subtask_id": a.subtask_id,
                    "capabilities": ["general"],
                    "rule": "S-SPAWN",
                    "agent_id": agent_id,
                    "request": spawn_request,
                }
            )
            existing_caps.add("general")
            proof.append(
                "router",
                "spawn_required",
                {"subtask": a.subtask_id, "caps": ["general"], "agent": agent_id},
            )
        if sub is not None and sub.assigned_agent_id is not None and a.needs_spawn:
            assigned = registry.get_required(sub.assigned_agent_id)
            assignments[index] = a.model_copy(
                update={
                    "agent_id": sub.assigned_agent_id,
                    "needs_spawn": False,
                    "score": score_agent(assigned, req),
                }
            )
        decision = decide(
            "execute",
            has_capability=not assignments[index].needs_spawn,
            has_tool=True,
            budget_left=budget,
            risk_trusted=True,
        )
        proof.append("policy", decision.rule_id, {"decision": str(decision.decision)})
    gaps: list[dict[str, object]] = []
    for t in required_tools or []:
        g = decide_tool_gap(t, available_tools)
        gaps.append({"tool": t, "action": g.action, "rule": g.rule_id})
        proof.append("forge", g.rule_id, {"tool": t, "action": g.action})
        if g.action == "BUILD":
            spec = (tool_specs or {}).get(t)
            if ops is None:
                proof.append(
                    "forge", "build_blocked", {"tool": t, "reason": "no forge ops configured"}
                )
                continue
            if spec is None:
                proof.append(
                    "forge", "build_blocked", {"tool": t, "reason": "no build spec supplied"}
                )
                continue
            code, tests = spec
            result = ops.build_tool_job(t, code, tests, tool_registry)
            proof.append(
                "forge",
                "self_publish",
                {
                    "tool": t,
                    "published": result.gate == "PASS" and not result.digest_conflict,
                    "registered": result.registered,
                    "gate": result.gate,
                    "digest_conflict": result.digest_conflict,
                    "report_id": result.report_id,
                    "sha256": result.sha256,
                },
            )
    object.__setattr__(
        proof,
        "artifact",
        {
            "task": task,
            "plan_id": graph.plan_id,
            "assignments": [a.model_dump() for a in assignments],
        },
    )
    return RunResult(
        plan_id=graph.plan_id,
        assignments=[a.model_dump() for a in assignments],
        spawns=spawns,
        tool_gaps=gaps,
        proof=proof,
    )


async def dispatch_assignments(
    result: RunResult,
    planner: AgentPlanner,
    *,
    delegate: AssignmentDelegate,
    journal: AssignmentJournal | None = None,
    max_parallel: int = DEFAULT_MAX_PARALLEL,
) -> RunResult:
    """Materialise planner-assigned subtasks as delegated children (gap #20, §20).

    Execution proceeds in topo levels via ``graph.ready_subtasks()``: for
    each level the claim phase (journal ASSIGNED -> RUNNING) completes for
    *all* ready subtasks before any delegate is awaited, preserving the
    journal invariant that a durable ASSIGNED row provably never started.
    Within a level, execution is bounded by ``max_parallel`` (default 1 =
    the pre-§20 sequential behaviour); a subtask whose dependency ended
    failed/uncertain/expired/skipped is recorded ``skipped`` and never
    dispatched. With a ``journal``, progressed records are never
    re-dispatched. Journal errors fail closed by propagating. The returned
    ``dispatches`` are ordered by subtask index regardless of completion
    order.
    """
    if max_parallel < 1:
        raise ValueError("max_parallel must be >= 1")
    graph = planner.get_plan(result.plan_id)
    if graph is None:
        raise ValueError(f"unknown plan {result.plan_id!r}")
    results: dict[str, dict[str, object]] = {}

    def _record_skipped(
        sub: Subtask, agent_id: str | None, detail: str, assignment_id: str | None = None
    ) -> None:
        result.proof.append("dispatch", "dispatch_skipped", {"subtask": sub.subtask_id})
        sub.status = SubtaskStatus.FAILED
        results[sub.subtask_id] = {
            "subtask_id": sub.subtask_id,
            "agent_id": agent_id,
            "status": "skipped",
            "child_task_id": None,
            "detail": _bounded(detail),
            "assignment_id": assignment_id,
        }

    def _finish(
        sub: Subtask,
        agent_id: str,
        assignment_id: str,
        generation: int,
        outcome: DispatchOutcome,
    ) -> dict[str, object]:
        if journal is not None:
            _journal_terminal(journal, assignment_id, generation, outcome)
        action = {
            "completed": "dispatched",
            "failed": "dispatch_failed",
            "uncertain": "dispatch_uncertain",
            "expired": "dispatch_expired",
        }[outcome.status]
        result.proof.append(
            "dispatch",
            action,
            {
                "subtask": sub.subtask_id,
                "agent": agent_id,
                "child_task_id": outcome.child_task_id,
                "detail": _bounded(outcome.detail),
            },
        )
        sub.status = (
            SubtaskStatus.COMPLETED if outcome.status == "completed" else SubtaskStatus.FAILED
        )
        return {
            "subtask_id": sub.subtask_id,
            "agent_id": agent_id,
            "status": outcome.status,
            "child_task_id": outcome.child_task_id,
            "detail": _bounded(outcome.detail),
            "assignment_id": assignment_id if journal is not None else None,
        }

    while len(results) < len(graph.subtasks):
        ready = [s for s in graph.ready_subtasks() if s.subtask_id not in results]
        if not ready:
            break
        claimed: list[tuple[Subtask, str, str, int]] = []
        # Claim phase: all journal writes for this level, synchronously,
        # before the first delegate await below.
        for sub in ready:
            agent_id = sub.assigned_agent_id
            if agent_id is None:
                _record_skipped(sub, None, "no assigned agent; nothing to dispatch")
                continue
            assignment_id = _journal_id("assign", result.plan_id, sub.subtask_id)
            generation = 0
            if journal is not None:
                record = _journal_assign(journal, result.plan_id, sub.subtask_id, agent_id)
                generation = record.generation
                if record.state != "ASSIGNED":
                    # Already dispatched (or terminal): never duplicate the
                    # work, never resume uncertain work.
                    _record_skipped(
                        sub,
                        agent_id,
                        f"assignment already {record.state}; not re-dispatched",
                        assignment_id,
                    )
                    continue
                journal.transition(
                    assignment_id=assignment_id,
                    generation=generation,
                    state="RUNNING",
                    at=_epoch_now(),
                )
            claimed.append((sub, agent_id, assignment_id, generation))
        if not claimed:
            continue
        if max_parallel == 1:
            for sub, agent_id, assignment_id, generation in claimed:
                outcome = await _delegate_one(delegate, sub, agent_id)
                results[sub.subtask_id] = _finish(sub, agent_id, assignment_id, generation, outcome)
        else:
            semaphore = asyncio.Semaphore(max_parallel)

            async def _run(
                item: tuple[Subtask, str, str, int],
                _semaphore: asyncio.Semaphore = semaphore,
            ) -> tuple[str, dict[str, object]]:
                sub, agent_id, assignment_id, generation = item
                async with _semaphore:
                    outcome = await _delegate_one(delegate, sub, agent_id)
                return sub.subtask_id, _finish(sub, agent_id, assignment_id, generation, outcome)

            for subtask_id, entry in await asyncio.gather(*(_run(item) for item in claimed)):
                results[subtask_id] = entry
    # Anything left has an unmet dependency (failed/uncertain/skipped dep,
    # unknown dep id, or a cycle): record it skipped, never dispatch it.
    completed_ids = {s.subtask_id for s in graph.subtasks if s.status is SubtaskStatus.COMPLETED}
    for sub in graph.subtasks:
        if sub.subtask_id in results:
            continue
        unmet = [dep for dep in sub.depends_on if dep not in completed_ids]
        detail = f"dependency unmet ({', '.join(unmet or sub.depends_on)}); skipped"
        _record_skipped(sub, sub.assigned_agent_id, detail)
    dispatches = [results[s.subtask_id] for s in graph.subtasks]
    return result.model_copy(update={"dispatches": dispatches})


async def _delegate_one(
    delegate: AssignmentDelegate, sub: Subtask, agent_id: str
) -> DispatchOutcome:
    """Await one delegate call; a raising delegate means the outcome is unknown."""
    try:
        return await delegate(sub, agent_id)
    except Exception as exc:  # noqa: BLE001 — unknown child fate maps to UNCERTAIN
        return DispatchOutcome(
            status="uncertain",
            child_task_id=None,
            detail=f"delegate error: {type(exc).__name__}",
        )


def _journal_assign(
    journal: AssignmentJournal, plan_id: str, subtask_id: str, agent_id: str
) -> AssignmentRecord:
    """Create (or fetch) the durable ASSIGNED record for one engine assignment."""
    assignment_id = _journal_id("assign", plan_id, subtask_id)
    try:
        return journal.get(assignment_id)
    except AssignmentJournalError:
        pass
    journal.assign(
        assignment_id=assignment_id,
        task_id=_journal_id("task", plan_id, subtask_id),
        worker_id=_journal_id("worker", agent_id),
        generation=0,
        at=_epoch_now(),
    )
    return journal.get(assignment_id)


def _journal_terminal(
    journal: AssignmentJournal, assignment_id: str, generation: int, outcome: DispatchOutcome
) -> None:
    """Record the honest terminal state of one delegated child."""
    state, wants_digest = _JOURNAL_TERMINAL[outcome.status]
    result_digest = None
    if wants_digest:
        result_digest = digest_json(
            {
                "child_task_id": outcome.child_task_id,
                "detail": _bounded(outcome.detail),
                "status": outcome.status,
            }
        )
    journal.transition(
        assignment_id=assignment_id,
        generation=generation,
        state=state,
        at=_epoch_now(),
        result_digest=result_digest,
    )
