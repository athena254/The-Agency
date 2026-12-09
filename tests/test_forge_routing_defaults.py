"""Forge routing defaults: striker routes use opencode's own free model.

Strikers (external opencode workers) must use opencode's free models,
matching ``BlacksmithOps``' default. The Felo model is reserved for the
internal apprentice lane only and must never appear as a striker route.
"""

from __future__ import annotations

import inspect

from agency.forge.orchestration import BlacksmithOps
from agency.forge.routing import resolve_route, route_job

OPENCODE_FREE_MODEL = "opencode/muse-ember-1.1-free"
RISKY_MODEL = "deepseek/deepseek-v4.1-flash-1017-free"


def test_standard_and_trivial_routes_use_opencode_free_model() -> None:
    assert resolve_route("standard", "add farewell").model == OPENCODE_FREE_MODEL
    assert resolve_route("trivial", "document greet").model == OPENCODE_FREE_MODEL
    assert route_job("Code: add farewell", "add a farewell function").model == OPENCODE_FREE_MODEL


def test_no_route_uses_felo_model() -> None:
    for job_class in ("trivial", "standard", "risky"):
        model = resolve_route(job_class, "x").model
        assert not model.startswith("felo/")
        assert "felo" not in model


def test_blacksmith_default_model_matches_striker_route() -> None:
    default = inspect.signature(BlacksmithOps.__init__).parameters["model"].default
    assert default == resolve_route("standard", "x").model


def test_risky_route_unchanged() -> None:
    risky = resolve_route("risky", "x")
    assert risky.model == RISKY_MODEL
    assert risky.role == "striker"
    assert risky.require_quorum is True
