"""U01 contract: every mounted prototype operation is classified exactly once.

The fixture (``tests/fixtures/unified_ui_operations.json``) is the
machine-readable form of
``docs/plans/mission-control-audit-2026-12-16/api.md``. This test enumerates
the routes actually mounted by the Playwright app factory - including routes
hidden from OpenAPI - and fails when a route is unclassified, or when the
fixture lists an operation the app no longer mounts.

Path parameters are normalized to ``{param}`` so a local parameter rename does
not break the contract while a path-shape change does.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.routing import Mount

from agency.prototype.e2e_app import create_e2e_app

FIXTURE = Path(__file__).with_name("fixtures") / "unified_ui_operations.json"
REPO_ROOT = Path(__file__).resolve().parents[1]

ACCESS_TYPES = frozenset(
    {"owner_bearer", "human_workspace", "machine", "bootstrap", "prototype_only"}
)
BROWSER_ACCESS = frozenset({"owner_bearer", "human_workspace", "bootstrap"})
MACHINE_EXCLUSION = "machine identity - never exposed to owner UI"
PROTOTYPE_EXCLUSION = "owner-pilot mode disables this route"
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})

# Explicit exclusions with reasons. Anything mounted and not listed here, or in
# the fixture, fails test_mounted_routes_and_fixture_operations_match_exactly.
FRAMEWORK_EXCLUSIONS: dict[tuple[str | None, str], str] = {
    (method, path): "FastAPI framework route (docs/OpenAPI); not part of the owner API surface"
    for method, path in (
        ("GET", "/openapi.json"),
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/redoc"),
    )
}

STATIC_EXCLUSIONS: dict[tuple[str | None, str], str] = {
    (None, "/assets"): "static asset mount; serves built UI files, not an API operation",
    ("GET", "/"): "static UI shell / entry redirect",
    ("GET", "/pilot"): "legacy Pilot HTML shell",
    ("GET", "/mission-control"): "Mission Control SPA shell",
    ("GET", "/mission-control/{param}"): "Mission Control SPA deep-link shell",
}

E2E_EXCLUSIONS: dict[tuple[str | None, str], str] = {
    (method, path): "E2E fixture handler - test-only, not part of the owner surface"
    for method, path in (
        ("POST", "/api/e2e/seed-workspace-channel"),
        ("POST", "/api/e2e/admit-owner-task"),
        ("POST", "/api/e2e/seed-repository-map"),
        ("POST", "/api/e2e/seed-forge-evidence"),
        ("POST", "/api/e2e/seed-ide-session"),
        ("POST", "/api/pilot/e2e/capability-journey/start"),
        ("POST", "/api/pilot/e2e/capability-journey/evidence"),
        ("POST", "/api/pilot/e2e/capability-journey/expire"),
        ("POST", "/api/pilot/e2e/skills/seed"),
        ("POST", "/api/pilot/e2e/agents/seed"),
    )
}

EXCLUSIONS: dict[tuple[str | None, str], str] = {
    **FRAMEWORK_EXCLUSIONS,
    **STATIC_EXCLUSIONS,
    **E2E_EXCLUSIONS,
}


def _normalize(path: str) -> str:
    normalized = re.sub(r"\{[^}]+\}", "{param}", path)
    return normalized.rstrip("/") or "/"


def _mounted(router: Any) -> Iterator[tuple[str | None, str]]:
    for route in router.routes:
        nested = getattr(route, "original_router", None)
        if nested is not None:
            # FastAPI includes routers lazily; resolve the nested prefix tree.
            yield from _mounted(nested)
            continue
        path = getattr(route, "path", None)
        if path is None:
            continue
        if isinstance(route, Mount):
            yield (None, _normalize(path))
            continue
        for method in sorted(getattr(route, "methods", None) or ()):
            if method in HTTP_METHODS:
                yield (method, _normalize(path))


@pytest.fixture(scope="module")
def mounted() -> set[tuple[str | None, str]]:
    # No server, no network, no lifespan: only the mounted route table.
    return set(_mounted(create_e2e_app()))


def _operations() -> list[dict[str, Any]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _pairs() -> dict[tuple[str, str], dict[str, Any]]:
    return {(op["method"], _normalize(op["normalized_path"])): op for op in _operations()}


def test_fixture_entries_are_well_formed() -> None:
    operations = _operations()
    pairs = [(op["method"], _normalize(op["normalized_path"])) for op in operations]
    assert len(pairs) == len(set(pairs)), "fixture operations must be unique"
    for op in operations:
        assert op["method"] in HTTP_METHODS, op
        assert op["access"] in ACCESS_TYPES, op
        has_destination = bool(op["ui_destination"])
        has_exclusion = bool(op["exclusion_reason"])
        assert has_destination != has_exclusion, (
            f"exactly one of ui_destination/exclusion_reason must be set: {op}"
        )


def test_every_browser_callable_operation_has_a_destination_or_exclusion() -> None:
    for op in _operations():
        if op["access"] in BROWSER_ACCESS:
            assert op["ui_destination"], op
        assert op["ui_destination"] or op["exclusion_reason"], op


def test_machine_and_prototype_only_operations_carry_the_documented_exclusion() -> None:
    for op in _operations():
        if op["access"] == "machine":
            assert op["exclusion_reason"] == MACHINE_EXCLUSION, op
            assert op["client"] is None, "the browser must never call a machine route"
        if op["access"] == "prototype_only":
            assert op["exclusion_reason"] == PROTOTYPE_EXCLUSION, op


def test_mounted_routes_and_fixture_operations_match_exactly(
    mounted: set[tuple[str | None, str]],
) -> None:
    fixture = set(_pairs())
    excluded = set(EXCLUSIONS)
    unclassified = mounted - fixture - excluded
    assert not unclassified, f"mounted but unclassified: {sorted(unclassified)}"
    orphaned = fixture - mounted
    assert not orphaned, f"classified but not mounted: {sorted(orphaned)}"
    assert not fixture & excluded, "an excluded route must not also be classified"


def test_exclusion_lists_describe_the_current_surface(
    mounted: set[tuple[str | None, str]],
) -> None:
    # Static and E2E exclusions are mounted today, so a stale entry must fail.
    # Framework exclusions are configuration-dependent (docs_url=None) and are
    # allowed to be absent.
    assert set(STATIC_EXCLUSIONS) <= mounted
    assert set(E2E_EXCLUSIONS) <= mounted
    for entry, reason in EXCLUSIONS.items():
        assert reason, entry


def test_client_and_test_references_point_at_real_files() -> None:
    for op in _operations():
        if op["client"]:
            file = op["client"].split(":", 1)[0]
            assert (REPO_ROOT / file).is_file(), op
        if op["test"]:
            file = op["test"].split("::", 1)[0]
            assert (REPO_ROOT / file).is_file(), op
