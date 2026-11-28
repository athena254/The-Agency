"""Strict-TDD tests for Phase 6 governance decision-identity adapter (governance.py)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest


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


@pytest.mark.parametrize(
    "fields",
    [("", "rubric", "subject"), ("task", "  ", "subject"), ("task", "rubric", "")],
)
def test_decision_id_rejects_blank_fields(fields: tuple[str, str, str]) -> None:
    from agency.forge.governance import make_decision_id

    with pytest.raises(ValueError, match="nonblank"):
        make_decision_id(*fields)


def test_decision_id_rejects_oversized_field() -> None:
    from agency.forge.governance import MAX_FIELD_CHARS, make_decision_id

    with pytest.raises(ValueError, match="bound"):
        make_decision_id("x" * (MAX_FIELD_CHARS + 1), "rubric", "subject")


def test_decision_id_distinguishes_packets() -> None:
    from agency.forge.governance import make_decision_id

    baseline = make_decision_id("t1", "rubric", "subject")
    assert baseline != make_decision_id("t2", "rubric", "subject")
    assert baseline != make_decision_id("t1", "other-rubric", "subject")
    assert baseline != make_decision_id("t1", "rubric", "other-subject")


def test_decision_id_is_not_an_authority_or_ledger() -> None:
    from agency.forge import governance

    assert set(governance.__all__) == {"MAX_FIELD_CHARS", "make_decision_id"}
