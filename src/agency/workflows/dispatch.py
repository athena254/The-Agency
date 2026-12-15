"""Workflow dispatch seam (C-2): blueprint pin guard + recoverable runs.

This is the normal-service entry point for dispatching a published workflow.
The operations map is explicit *deployment configuration* supplied by the
caller — it is deliberately not read from the registry (the registry stores
immutable definitions only, never callables).

Pin rule: when a blueprint is given, its ``workflow_refs`` must contain the
exact ``(workflow_id, version)`` being dispatched, otherwise dispatch is
refused before any operation runs (zero ops, no run record). Dispatch always
goes through :meth:`WorkflowExecutor.run_recoverable`, so the registry must
be file-backed (``:memory:`` is refused by the executor).

Startup recovery reuses the executor's existing semantics unchanged:
``reconcile()`` marks crashed ``RUNNING`` recoverable runs ``INDETERMINATE``,
and ``resume()`` replays only steps that are not already ``ok`` and whose
operations are replay-safe.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agency.workflows.executor import Authorizer, Operation, WorkflowExecutor
from agency.workflows.recovery import RecoverableRun
from agency.workflows.registry import WorkflowRegistry


def _normalize_refs(blueprint: Any) -> tuple[tuple[str, str], ...] | None:
    """Extract pinned ``(workflow_id, version)`` refs from a blueprint-like value.

    Accepts a factory ``Blueprint`` (``workflow_refs`` attribute), a mapping
    with a ``workflow_refs`` key, or any object exposing ``workflow_refs``.
    Entries may be pairs or mappings with ``id``/``workflow_id`` + ``version``.
    Returns ``None`` when no refs can be read (pin unverifiable).
    """
    refs: Any = None
    if isinstance(blueprint, Mapping):
        refs = blueprint.get("workflow_refs")
    else:
        refs = getattr(blueprint, "workflow_refs", None)
    if refs is None:
        return None
    if isinstance(refs, (str, bytes)) or not isinstance(refs, Sequence):
        return None
    out: list[tuple[str, str]] = []
    for entry in refs:
        if isinstance(entry, Mapping):
            wid = entry.get("id", entry.get("workflow_id"))
            ver = entry.get("version")
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            wid, ver = entry
        else:
            wid = getattr(entry, "workflow_id", getattr(entry, "id", None))
            ver = getattr(entry, "version", None)
        if not isinstance(wid, str) or not isinstance(ver, str):
            return None
        out.append((wid, ver))
    return tuple(out)


def _require_pin(
    workflow_id: str,
    version: str,
    blueprint: Any,
) -> None:
    if blueprint is None:
        return
    refs = _normalize_refs(blueprint)
    if refs is None:
        raise ValueError(
            "workflow pin unverifiable: blueprint workflow_refs unreadable "
            f"(refusing {(workflow_id, version)!r}; zero ops)."
        )
    if (workflow_id, version) not in refs:
        raise ValueError(
            f"workflow pin mismatch: blueprint does not pin {(workflow_id, version)!r} "
            f"(pinned: {refs!r}); refusing dispatch with zero ops."
        )


class WorkflowDispatcher:
    """Pin-guarded dispatch + startup recovery over a workflow registry.

    ``operations`` is the deployment-configured callable map keyed by the
    operation names used in workflow definitions. ``replay_safe`` names the
    subset whose operations may be replayed by ``resume`` (executor semantics).
    """

    def __init__(
        self,
        registry: WorkflowRegistry,
        operations: Mapping[str, Operation] | None = None,
        authorizer: Authorizer | None = None,
        *,
        replay_safe: frozenset[str] | set[str] = frozenset(),
        operation_versions: dict[str, str] | None = None,
    ) -> None:
        if not isinstance(registry, WorkflowRegistry):
            raise TypeError("registry must be a WorkflowRegistry.")
        self._registry = registry
        self._operations: dict[str, Operation] = dict(operations or {})
        self._authorizer = authorizer
        self._replay_safe = frozenset(replay_safe)
        self._operation_versions = (
            dict(operation_versions) if operation_versions is not None else None
        )

    @property
    def registry(self) -> WorkflowRegistry:
        return self._registry

    def _executor(self, required_workflow_ref: tuple[str, str] | None = None) -> WorkflowExecutor:
        return WorkflowExecutor(
            self._registry,
            self._operations,
            authorizer=self._authorizer,
            replay_safe=self._replay_safe,
            operation_versions=self._operation_versions,
            required_workflow_ref=required_workflow_ref,
        )

    def dispatch(
        self,
        workflow_id: str,
        version: str,
        inputs: dict[str, object],
        actor_id: str,
        *,
        blueprint: Any = None,
    ) -> RecoverableRun:
        """Run a pinned workflow recoverably; wrong pin refuses with zero ops."""
        _require_pin(workflow_id, version, blueprint)
        # Defence in depth (H-4): the executor itself is pinned to this ref.
        return self._executor(required_workflow_ref=(workflow_id, version)).run_recoverable(
            workflow_id, version, inputs, actor_id
        )

    def resume(
        self,
        run_id: str,
        inputs: dict[str, object],
        actor_id: str,
        *,
        blueprint: Any = None,
    ) -> RecoverableRun:
        """Resume an INDETERMINATE run; replays only not-ok replay-safe steps."""
        stored = self._registry.get_recoverable_run(run_id)
        if blueprint is not None:
            _require_pin(stored.workflow_id, stored.version, blueprint)
        return self._executor(required_workflow_ref=(stored.workflow_id, stored.version)).resume(
            run_id, inputs, actor_id
        )

    def reconcile(self) -> list[RecoverableRun]:
        """Mark crashed RUNNING recoverable runs INDETERMINATE (executor semantics)."""
        return self._executor().reconcile()

    def reconcile_startup(self) -> list[RecoverableRun]:
        """Startup recovery: reconcile crashed runs left by a previous process."""
        return self.reconcile()

    def incomplete_runs(self) -> list[RecoverableRun]:
        """Recoverable runs still RUNNING or INDETERMINATE, oldest first."""
        return self._registry.list_recoverable_runs(
            "RUNNING"
        ) + self._registry.list_recoverable_runs("INDETERMINATE")


__all__ = ["WorkflowDispatcher"]
