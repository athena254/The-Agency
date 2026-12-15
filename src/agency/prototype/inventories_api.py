"""Read-only owner inventory projections for factory blueprints, prompts and workflows.

Browsing these surfaces reads existing registries only. No tool, command, hook or
workflow execution is performed, and no prompt body, definition body or secret is
returned.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agency.prototype.pilot import _boundary

router = APIRouter(prefix="/api/pilot/inventories", tags=["owner-inventories"])

Kind = Literal["blueprints", "prompts", "workflows"]
KINDS: tuple[Kind, ...] = ("blueprints", "prompts", "workflows")
SCHEMA_VERSION = "1"
MAX_ROWS = 100
_SECRET_RE = re.compile(r"(?i)(api.?key|secret|token|password|passwd|credential|bearer)")
_SOURCES: dict[Kind, str] = {
    "blueprints": "agent_factory",
    "prompts": "prompt_registry",
    "workflows": "workflow_registry",
}


def _text(value: Any, limit: int = 200) -> str | None:
    if value is None or isinstance(value, (bool, bytes)):
        return None
    text = str(value).strip()
    if not text or _SECRET_RE.search(text):
        return None
    return text[:limit]


def _status(value: Any) -> str | None:
    return _text(getattr(value, "value", None)) if value is not None else None


def _clean_row(id: Any, version: Any, state: Any, provenance: Any) -> dict[str, str]:
    return {
        "id": _text(id) or "unknown",
        "version": _text(version) or "unknown",
        "state": _status(state) or _text(state) or "unknown",
        "provenance": _text(provenance) or "unknown",
    }


def registered_paths(routes: Any) -> set[str]:
    """Resolve router paths including nested ``original_router`` wrappers."""
    found: set[str] = set()
    for route in routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            found |= registered_paths(getattr(nested, "routes", ()))
        else:
            found.add(str(getattr(route, "path", "")))
    return found


def _mounted(app: Any, kind: Kind) -> bool:
    prefix = f"/api/pilot/inventories/{kind}"
    return any(path.startswith(prefix) for path in registered_paths(getattr(app, "routes", ())))


def _orchestrator(app: Any) -> Any:
    butler = getattr(app.state, "butler", None)
    return getattr(butler, "_orchestrator", None) or getattr(butler, "orchestrator", None)


def _source_for(app: Any, kind: Kind) -> Any:
    orch = _orchestrator(app)
    if kind == "blueprints":
        factory = getattr(orch, "_factory", None) or getattr(app.state, "factory", None)
        return factory if callable(getattr(factory, "list_versions", None)) else None
    if kind == "prompts":
        registry = getattr(app.state, "prompt_registry", None)
        if registry is None and orch is not None:
            config = getattr(orch, "_config", None)
            if isinstance(config, dict):
                registry = config.get("prompt_registry")
        return registry if callable(getattr(registry, "list_specs", None)) else None
    registry = getattr(app.state, "workflow_registry", None)
    if registry is None and orch is not None:
        registry = getattr(orch, "_workflow_registry", None)
    return registry if callable(getattr(registry, "list_versions", None)) else None


def _blueprint_rows(factory: Any) -> list[dict[str, str]] | None:
    conn = getattr(factory, "_conn", None)
    if conn is None:
        return None
    identifiers = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT blueprint_id FROM blueprints ORDER BY blueprint_id LIMIT ?",
            (MAX_ROWS,),
        ).fetchall()
    ]
    rows: list[dict[str, str]] = []
    for blueprint_id in identifiers:
        for blueprint in factory.list_versions(blueprint_id)[:MAX_ROWS]:
            rows.append(
                _clean_row(
                    blueprint_id,
                    getattr(blueprint, "version", None),
                    getattr(blueprint, "status", None),
                    getattr(blueprint, "creator", None) or _SOURCES["blueprints"],
                )
            )
        if len(rows) >= MAX_ROWS:
            break
    return rows[:MAX_ROWS]


def _prompt_rows(registry: Any) -> list[dict[str, str]] | None:
    specs = registry.list_specs()
    if not isinstance(specs, list):
        return None
    return [
        _clean_row(
            getattr(spec, "prompt_id", None),
            getattr(spec, "version", None),
            getattr(spec, "status", None),
            getattr(spec, "provenance", None) or _SOURCES["prompts"],
        )
        for spec in specs[:MAX_ROWS]
    ]


def _workflow_rows(registry: Any) -> list[dict[str, str]] | None:
    conn = getattr(registry, "_conn", None)
    if conn is None:
        return None
    pairs = conn.execute(
        "SELECT workflow_id, version FROM workflow_definitions ORDER BY rowid LIMIT ?", (MAX_ROWS,)
    ).fetchall()
    return [
        _clean_row(workflow_id, version, "registered", _SOURCES["workflows"])
        for workflow_id, version in pairs
    ]


_BUILDERS = {
    "blueprints": _blueprint_rows,
    "prompts": _prompt_rows,
    "workflows": _workflow_rows,
}


def _read(app: Any, kind: Kind) -> tuple[list[dict[str, str]] | None, str]:
    if not _mounted(app, kind):
        return None, f"{kind}_route_unmounted"
    source = _source_for(app, kind)
    if source is None:
        return None, f"{kind}_registry_unavailable"
    try:
        rows = _BUILDERS[kind](source)
    except Exception:  # noqa: BLE001 - a degraded registry is reported, never fatal.
        return None, f"{kind}_read_failed"
    if rows is None:
        return None, f"{kind}_read_failed"
    return rows, f"owner_{kind}_read_only"


def inventory_state(app: Any, kind: Kind) -> dict[str, Any]:
    """Discovery entry backed by the same read used by the inventory route."""
    from agency.prototype.capability_copy import copy_for

    rows, reason = _read(app, kind)
    available = rows is not None
    message, fix = copy_for(reason, available=available)
    return {"available": available, "reason": reason, "message": message, "fix": fix}


def schedule_feed_state(app: Any) -> dict[str, Any]:
    """Availability of the optional confirmed-schedule feed, separate from CRUD."""
    from agency.prototype.capability_copy import copy_for

    provider = getattr(app.state, "scheduler_occurrences", None)
    if callable(provider):
        reason = "durable_confirmed_occurrences"
        message, fix = copy_for(reason, available=True)
        return {"available": True, "reason": reason, "message": message, "fix": fix}
    reason = "no_durable_confirmed_occurrence_source"
    message, fix = copy_for(reason, available=False)
    return {"available": False, "reason": reason, "message": message, "fix": fix}


def _project(app: Any, kind: Kind) -> dict[str, Any]:
    from agency.prototype.capability_copy import copy_for

    rows, reason = _read(app, kind)
    available = rows is not None
    message, fix = copy_for(reason, available=available)
    return {
        "available": available,
        "reason": reason,
        "message": message,
        "fix": fix,
        "version": SCHEMA_VERSION,
        "state": "read_only" if available else "unavailable",
        "provenance": _SOURCES[kind] if available else "none",
        "rows": rows if rows is not None else [],
    }


@router.get("/blueprints")
async def blueprints(request: Request) -> JSONResponse:
    await _boundary(request)
    return JSONResponse(content=_project(request.app, "blueprints"))


@router.get("/prompts")
async def prompts(request: Request) -> JSONResponse:
    await _boundary(request)
    return JSONResponse(content=_project(request.app, "prompts"))


@router.get("/workflows")
async def workflows(request: Request) -> JSONResponse:
    await _boundary(request)
    return JSONResponse(content=_project(request.app, "workflows"))


__all__ = [
    "KINDS",
    "SCHEMA_VERSION",
    "blueprints",
    "inventory_state",
    "prompts",
    "registered_paths",
    "router",
    "schedule_feed_state",
    "workflows",
]
