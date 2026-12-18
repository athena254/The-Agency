"""LLM tool-calling driver — JSON protocol loop over a ToolRegistry."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from pydantic import BaseModel, Field

from agency.kernel.audit import BetaAuditLog
from agency.llm.metered import (
    MeteredBinding,
    MeteredDenied,
    MeteredError,
    MeteredModel,
)
from agency.tools.base import ALLOWED_TOOLS_RESOLVER_KEY, BetaPrincipal, ToolContext

logger = structlog.get_logger(__name__)

_INVALID_JSON_OBSERVATION = (
    "Your last response was not valid JSON with 'action' or 'final'. "
    "Respond with exactly one JSON object."
)
_FORCED_FINAL_MESSAGE = 'You have used all tool calls. Answer now with {"final": ...}'
_FALLBACK_MAX_ITERATIONS = "Maximum tool iterations reached without a final answer."
_FALLBACK_PARSE_FAILURE = "Could not produce a final answer."
_LIST_EVIDENCE_KEYS = ("urls", "sources", "queries", "url")


class ToolLoopStep(BaseModel):
    """One executed tool call within the loop."""

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    duration_ms: int = 0
    error: str | None = None


class ToolLoopResult(BaseModel):
    """Outcome of a full tool-calling loop."""

    final_answer: str
    steps: list[ToolLoopStep] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    # Generation attempts, including failures; not provider quota authority.
    llm_calls: int = 0
    status: str = "completed"


def _extract_json(text: str) -> dict[str, Any] | None:
    """Return the first balanced ``{...}`` block parsed as a dict.

    Tolerant of code fences, leading prose, and trailing prose. Uses a
    brace-depth scanner that respects JSON string quoting and escapes
    (not regex-only). Returns None when no valid JSON object is found.
    """
    if not text:
        return None
    start: int | None = None
    depth = 0
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                candidate = text[start : i + 1]
                try:
                    parsed = json.loads(candidate)
                except (json.JSONDecodeError, ValueError):
                    start = None
                    continue
                if isinstance(parsed, dict):
                    return parsed
                start = None
    return None


def _truncate(value: str, limit: int = 2000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit]


def _ctx_allowed_tools(ctx: ToolContext) -> frozenset[str] | set[str] | None:
    """Allowlist carried on the context; None advertises the full registry.

    Hidden tools never reach the model (PLAN_TOOL_PROVISIONING §3.5):
    when the context carries ``metadata["allowed_tools"]``, only those
    specs are advertised in the prompt.
    """
    metadata = getattr(ctx, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    allowed = metadata.get("allowed_tools")
    if isinstance(allowed, (frozenset, set)):
        return allowed
    return None


def _refresh_allowed_tools(ctx: ToolContext) -> None:
    """Narrow the context allowlist from its per-call resolver, if any.

    The orchestrator attaches a resolver beside the task-start snapshot so a
    revocation, a non-ACTIVE blueprint, or a deregistered agent between tool
    calls of one task denies the calls that remain. Resolution only narrows:
    a failing resolver yields an empty allowlist (fail closed, never
    legacy-open) and a ``None`` result leaves the snapshot untouched.
    """
    metadata = getattr(ctx, "metadata", None)
    if not isinstance(metadata, dict):
        return
    resolver = metadata.get(ALLOWED_TOOLS_RESOLVER_KEY)
    if not callable(resolver):
        return
    try:
        resolved = resolver()
    except Exception:  # noqa: BLE001 - no authority on resolver failure
        resolved = frozenset()
    if resolved is None:
        return
    fresh = frozenset(resolved)
    current = metadata.get("allowed_tools")
    if isinstance(current, (frozenset, set)):
        fresh &= frozenset(current)
    metadata["allowed_tools"] = fresh


class ToolDriver:
    """Run the JSON tool-calling protocol loop for any text LLM."""

    def __init__(self, registry: Any, llm: Any, max_tool_iterations: int = 6) -> None:
        self._registry = registry
        self._llm = llm
        self._max_tool_iterations = max_tool_iterations
        self._log = structlog.get_logger(__name__)

    def _build_prompt(
        self,
        task: str,
        system_prompt: str,
        tool_specs: list[Any],
        history: list[Any],
    ) -> str:
        """Assemble the unified JSON-protocol prompt."""
        spec_dicts: list[dict[str, Any]] = []
        for spec in tool_specs:
            spec_dicts.append(
                {
                    "name": getattr(spec, "name", ""),
                    "description": getattr(spec, "description", ""),
                    "parameters": getattr(spec, "parameters", {}),
                }
            )
        lines: list[str] = [system_prompt.strip(), "", "AVAILABLE TOOLS:", json.dumps(spec_dicts)]
        if history:
            lines.append("")
            lines.append("Conversation so far:")
            for i, turn in enumerate(history, start=1):
                if isinstance(turn, dict):
                    assistant = str(turn.get("assistant", turn.get("you", "")))
                    observation = str(turn.get("observation", turn.get("tool_result", "")))
                elif isinstance(turn, (tuple, list)) and len(turn) == 2:
                    assistant, observation = str(turn[0]), str(turn[1])
                else:
                    assistant, observation = str(turn), ""
                lines.append(f"{i}. You: {assistant}")
                if observation:
                    lines.append(f"{i}. Tool result: {_truncate(json.dumps(observation))}")
        lines.extend(
            [
                "",
                f"Task: {task}",
                "",
                "Respond with EXACTLY ONE JSON object, nothing else:",
                '- To use a tool: {"action": {"name": "<tool>", "args": {...}}}',
                (
                    '- When you have enough information to answer: {"final": '
                    '"<your complete answer with citations>"}'
                ),
            ]
        )
        return "\n".join(lines)

    def _aggregate_evidence(self, evidence: dict[str, Any], result: Any) -> None:
        result_evidence = getattr(result, "evidence", None) or {}
        if not isinstance(result_evidence, dict):
            return
        for key in _LIST_EVIDENCE_KEYS:
            value = result_evidence.get(key)
            if value is None:
                continue
            items = value if isinstance(value, list) else [value]
            # Normalize singular "url" into the shared "urls" bucket.
            bucket_key = "urls" if key == "url" else key
            bucket = evidence.setdefault(bucket_key, [])
            for item in items:
                if item not in bucket:
                    bucket.append(item)
        engine = result_evidence.get("engine")
        if engine is not None and not isinstance(engine, (list, dict)):
            evidence["engine"] = engine

    def _summarize_result(self, tool_name: str, result: Any) -> str:
        if getattr(result, "ok", False):
            try:
                output = json.dumps(getattr(result, "output", None), default=str)
            except (TypeError, ValueError):
                output = str(getattr(result, "output", None))
            return f"Tool '{tool_name}' succeeded: {_truncate(output)}"
        error = getattr(result, "error", None) or "unknown error"
        return f"Tool '{tool_name}' failed: {error}"

    def _owner_binding(self, ctx: ToolContext) -> tuple[Any, ...]:
        from agency.admission.models import OwnerExecutionGrant, OwnerMeteredBinding, PilotError
        from agency.admission.policy import OwnerToolPolicy
        from agency.tools.registry import ToolRegistry

        if (
            type(self._llm) is not MeteredModel
            or type(self._registry) is not ToolRegistry
            or type(self._registry._owner_policy) is not OwnerToolPolicy
            or self._registry._beta_policy is not None
            or type(ctx.owner_grant) is not OwnerExecutionGrant
            or type(ctx.audit) is not BetaAuditLog
            or self._registry._audit is not ctx.audit
            or self._llm.audit is not ctx.audit
        ):
            raise PilotError("forbidden")
        binding = self._llm.binding
        if type(binding) is not OwnerMeteredBinding or binding.grant is not ctx.owner_grant:
            raise PilotError("forbidden")
        return (self._registry, self._llm, binding, self._registry._owner_binding(ctx))

    async def _check_owner(self, ctx: ToolContext, binding: tuple[Any, ...]) -> None:
        from agency.admission.models import PilotError

        registry, model, model_binding, tool_binding = binding
        if (
            self._registry is not registry
            or self._llm is not model
            or model.binding is not model_binding
            or model_binding.grant is not ctx.owner_grant
            or model.audit is not ctx.audit
        ):
            raise PilotError("forbidden")
        await registry._check_owner(ctx, tool_binding)
        if (
            self._registry is not registry
            or self._llm is not model
            or model.binding is not model_binding
            or model_binding.grant is not ctx.owner_grant
            or model.audit is not ctx.audit
        ):
            raise PilotError("forbidden")

    async def _generate(self, prompt: str, context: dict[str, Any]) -> Any:
        from agency.admission.models import OwnerMeteredBinding

        if (
            type(self._llm) is MeteredModel
            and (
                isinstance(context.get("beta_principal"), BetaPrincipal)
                or context.get("owner_grant") is not None
            )
            and not isinstance(self._llm.binding, (MeteredBinding, OwnerMeteredBinding))
        ):
            # A metered request must keep its real principal and exact concrete
            # model; never fabricate an identity or degrade to a duck-typed LLM.
            raise MeteredDenied("metered: budget unavailable")
        try:
            return await self._llm.generate(prompt, context)
        except (MeteredDenied, MeteredError):
            raise
        except (Exception, asyncio.CancelledError) as exc:
            # Required outcome persistence may fail/be interrupted after dispatch.
            # Do not let the gateway downgrade uncertainty into ordinary failure.
            if type(self._llm) is MeteredModel:
                raise MeteredError("metered: model unavailable") from exc
            raise

    async def run(
        self,
        task: str,
        system_prompt: str,
        ctx: ToolContext,
        max_tool_iterations: int | None = None,
    ) -> ToolLoopResult:
        """Run the tool loop until a final answer, limit, or LLM error."""
        budget = (
            max_tool_iterations if max_tool_iterations is not None else self._max_tool_iterations
        )
        steps: list[ToolLoopStep] = []
        evidence: dict[str, Any] = {}
        history: list[dict[str, str]] = []
        llm_calls = 0
        parse_failures = 0
        tool_calls = 0
        from agency.admission.models import OwnerMeteredBinding, PilotError

        owner = (
            ctx.owner_grant is not None
            or getattr(self._registry, "_owner_policy", None) is not None
            or isinstance(getattr(self._llm, "binding", None), OwnerMeteredBinding)
        )
        owner_binding = self._owner_binding(ctx) if owner else None
        if owner_binding is not None:
            await self._check_owner(ctx, owner_binding)
        task_id = getattr(ctx, "task_id", "")
        strict_registry = getattr(self._registry, "_beta_policy", None) is not None
        beta_path = strict_registry or ctx.beta_principal is not None
        if beta_path and (not strict_registry or ctx.beta_principal is None):
            return ToolLoopResult(final_answer="Beta tool unavailable.", status="tool_error")
        metered = None
        if beta_path:
            # No scripted/duck-typed model or subclass can bypass the concrete
            # request-bound metering seam, even when it returns a final answer
            # without invoking a tool. Test doubles belong below this boundary.
            if type(self._llm) is not MeteredModel:
                return ToolLoopResult(final_answer="Beta tool unavailable.", status="tool_error")
            binding = self._llm.binding
            if (
                not isinstance(binding, MeteredBinding)
                or not isinstance(ctx.beta_principal, BetaPrincipal)
                or ctx.beta_principal.private_chat is not True
                or binding.principal != ctx.beta_principal
                or type(ctx.audit) is not BetaAuditLog
                or self._llm.audit is not ctx.audit
            ):
                return ToolLoopResult(final_answer="Beta tool unavailable.", status="tool_error")
            metered = self._llm

        specs: list[Any] = []
        allowed_tools = _ctx_allowed_tools(ctx)
        try:
            if allowed_tools is None:
                specs = list(self._registry.list_specs())
            else:
                specs = list(self._registry.list_specs(allowed_tools=allowed_tools))
        except Exception as exc:  # noqa: BLE001 — driver must still run
            if beta_path:
                return ToolLoopResult(final_answer="Beta tool unavailable.", status="tool_error")
            self._log.warning("driver.list_specs_failed", error=str(exc))

        while True:
            prompt = self._build_prompt(task, system_prompt, specs, history)
            if owner:
                llm_context: dict[str, Any] = {
                    "owner_grant": ctx.owner_grant,
                    "task_id": task_id,
                    "strict": True,
                }
            elif metered is not None:
                llm_context = {
                    "task_id": task_id,
                    "strict": True,
                    "beta_principal": ctx.beta_principal,
                }
            else:
                llm_context = {"task_id": task_id, "strict": True}
            llm_calls += 1
            try:
                if owner_binding is not None:
                    await self._check_owner(ctx, owner_binding)
                raw = await self._generate(prompt, llm_context)
                if owner_binding is not None:
                    await self._check_owner(ctx, owner_binding)
            except (MeteredDenied, MeteredError, PilotError):
                # Preserve the blocking type through the executor/gateway.
                raise
            except Exception as exc:  # noqa: BLE001 — surfaced as llm_error
                return ToolLoopResult(
                    final_answer=("Model unavailable." if beta_path else f"LLM error: {exc}"),
                    steps=steps,
                    evidence=evidence,
                    llm_calls=llm_calls,
                    status="llm_error",
                )
            raw_text = raw if isinstance(raw, str) else str(raw)
            parsed = _extract_json(raw_text)

            final = parsed.get("final") if isinstance(parsed, dict) else None
            if isinstance(final, str) and final.strip():
                return ToolLoopResult(
                    final_answer=final,
                    steps=steps,
                    evidence=evidence,
                    llm_calls=llm_calls,
                    status="completed",
                )

            action = parsed.get("action") if isinstance(parsed, dict) else None
            if (
                isinstance(action, dict)
                and isinstance(action.get("name"), str)
                and action["name"].strip()
                and isinstance(action.get("args", {}), dict)
            ):
                parse_failures = 0
                tool_name: str = action["name"].strip()
                args: dict[str, Any] = action.get("args", {})
                try:
                    if owner_binding is not None:
                        await self._check_owner(ctx, owner_binding)
                    _refresh_allowed_tools(ctx)
                    result = await self._registry.call(tool_name, args, ctx)
                    if owner_binding is not None:
                        await self._check_owner(ctx, owner_binding)
                except (MeteredDenied, MeteredError, PilotError):
                    raise
                except Exception as exc:  # noqa: BLE001 — surfaced as a failed step
                    result = _failed_result(tool_name, f"{type(exc).__name__}: {exc}")
                if owner and not getattr(result, "ok", False):
                    raise PilotError("forbidden")
                error_text = getattr(result, "error", None)
                audit_status = getattr(result, "evidence", {}).get("status")
                # Strict registry still fails closed when identity is absent
                # or registry.call raises. Ordinary tools may use the same
                # evidence status names without implying a beta audit gate.
                beta_failure = beta_path
                if beta_failure and not getattr(result, "ok", False):
                    # A beta denial, audit failure or uncertain post-call outcome
                    # cannot be turned into a successful model-written final.
                    # Do not echo tool errors or sensitive args to the caller.
                    audit_error = error_text == "beta audit unavailable" or audit_status in (
                        "FAILED",
                        "INDETERMINATE",
                    )
                    return ToolLoopResult(
                        final_answer=(
                            "Beta audit unavailable." if audit_error else "Beta tool unavailable."
                        ),
                        steps=[
                            ToolLoopStep(
                                tool="beta_denied",
                                args={},
                                ok=False,
                                error=(
                                    "beta audit unavailable"
                                    if audit_error
                                    else "beta policy denied"
                                ),
                            ),
                        ],
                        evidence={},
                        llm_calls=llm_calls,
                        status="audit_error" if audit_error else "tool_error",
                    )
                steps.append(
                    ToolLoopStep(
                        tool=tool_name,
                        args=args,
                        ok=bool(getattr(result, "ok", False)),
                        duration_ms=int(getattr(result, "duration_ms", 0) or 0),
                        error=getattr(result, "error", None),
                    )
                )
                self._aggregate_evidence(evidence, result)
                observation = self._summarize_result(tool_name, result)
                history.append({"assistant": raw_text, "observation": observation})
                tool_calls += 1
                if tool_calls >= budget:
                    forced_prompt = self._build_prompt(
                        task,
                        system_prompt,
                        specs,
                        [*history, {"assistant": "", "observation": _FORCED_FINAL_MESSAGE}],
                    )
                    if owner:
                        forced_context: dict[str, Any] = {
                            "owner_grant": ctx.owner_grant,
                            "task_id": task_id,
                            "strict": True,
                        }
                    elif metered is not None:
                        forced_context = {
                            "task_id": task_id,
                            "strict": True,
                            "beta_principal": ctx.beta_principal,
                        }
                    else:
                        forced_context = {"task_id": task_id, "strict": True}
                    llm_calls += 1
                    try:
                        if owner_binding is not None:
                            await self._check_owner(ctx, owner_binding)
                        forced_raw = await self._generate(forced_prompt, forced_context)
                        if owner_binding is not None:
                            await self._check_owner(ctx, owner_binding)
                    except (MeteredDenied, MeteredError, PilotError):
                        raise
                    except Exception as exc:  # noqa: BLE001
                        return ToolLoopResult(
                            final_answer=(
                                "Model unavailable." if beta_path else f"LLM error: {exc}"
                            ),
                            steps=steps,
                            evidence=evidence,
                            llm_calls=llm_calls,
                            status="llm_error",
                        )
                    forced_text = forced_raw if isinstance(forced_raw, str) else str(forced_raw)
                    forced_parsed = _extract_json(forced_text)
                    forced_final = (
                        forced_parsed.get("final") if isinstance(forced_parsed, dict) else None
                    )
                    if isinstance(forced_final, str) and forced_final.strip():
                        return ToolLoopResult(
                            final_answer=forced_final,
                            steps=steps,
                            evidence=evidence,
                            llm_calls=llm_calls,
                            status="completed",
                        )
                    return ToolLoopResult(
                        final_answer=forced_text.strip() or _FALLBACK_MAX_ITERATIONS,
                        steps=steps,
                        evidence=evidence,
                        llm_calls=llm_calls,
                        status="max_iterations",
                    )
                continue

            parse_failures += 1
            if parse_failures >= 2:
                return ToolLoopResult(
                    final_answer=_FALLBACK_PARSE_FAILURE,
                    steps=steps,
                    evidence=evidence,
                    llm_calls=llm_calls,
                    status="parse_error",
                )
            history.append({"assistant": raw_text, "observation": _INVALID_JSON_OBSERVATION})


def _failed_result(tool_name: str, error: str) -> Any:
    from agency.tools.base import ToolResult

    return ToolResult(tool=tool_name, ok=False, error=error)


__all__ = [
    "ToolDriver",
    "ToolLoopResult",
    "ToolLoopStep",
]
