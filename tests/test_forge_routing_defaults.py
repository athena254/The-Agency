"""Forge routing defaults: apprentice-only.

The owner removed external strikers from Forge: every route assigns the
internal apprentice with no route model (the native forge LLM config is the
sole model source). Risky work is refused to apprentices and blocks at
dispatch -- no human gate runs it.
"""

from __future__ import annotations

import inspect

from agency.forge.orchestration import BlacksmithOps
from agency.forge.routing import resolve_route, route_job


def test_every_route_assigns_apprentice_with_no_route_model() -> None:
    for job_class in ("trivial", "standard", "risky"):
        route = resolve_route(job_class, "x")
        assert route.role == "apprentice"
        assert route.model == ""
    assert route_job("Code: add farewell", "add a farewell function").role == "apprentice"
    assert route_job("Docs: document greet", "document it").role == "apprentice"


def test_blacksmith_default_model_is_empty_apprentice_only() -> None:
    default = inspect.signature(BlacksmithOps.__init__).parameters["model"].default
    assert default == ""


def test_risky_route_still_requires_quorum() -> None:
    risky = resolve_route("risky", "x")
    assert risky.role == "apprentice"
    assert risky.require_quorum is True
