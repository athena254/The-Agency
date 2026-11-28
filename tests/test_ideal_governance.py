"""Strict-TDD tests for Phase 6 governance decision ledger (governance.py)."""

from __future__ import annotations

import hashlib
from pathlib import Path


def test_governance_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/governance.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


def test_decision_id_is_stable_bounded_sha256_key() -> None:
    from agency.forge.correlation import make_key
    from agency.forge.governance import make_decision_id

    first = make_decision_id("task-1", "rubric", "subject-1")
    second = make_decision_id("task-1", "rubric", "subject-1")
    assert first == second
    assert first == hashlib.sha256(b"task-1|rubric|subject-1").hexdigest()[:32]
    assert first == make_key("task-1", "rubric", "subject-1")
    assert len(first) == 32


# __SLICE_SENTINEL__
