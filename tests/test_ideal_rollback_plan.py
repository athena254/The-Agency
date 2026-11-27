"""Tests for the bounded, fail-closed rollback-plan model and loader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.rollback_plan import (
    RollbackPlan,
    load_rollback_plan,
    mark_rehearsed,
    validate_rollback_plan,
)


def _write_plan(path: Path, **overrides: object) -> Path:
    data: dict[str, object] = {
        "plan_id": "plan-1",
        "target": "staging",
        "owner": "alice",
        "steps": ["snapshot current release", "deploy previous image"],
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_load_valid_plan_round_trip(tmp_path: Path):
    _write_plan(tmp_path / "plan.json")
    plan = load_rollback_plan("plan.json", base_dir=tmp_path)
    assert plan.plan_id == "plan-1"
    assert plan.target == "staging"
    assert plan.owner == "alice"
    assert plan.steps == ("snapshot current release", "deploy previous image")
    assert plan.verified is False


def test_load_missing_file_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_rollback_plan("missing.json", base_dir=tmp_path)


def test_load_malformed_json_raises_value_error(tmp_path: Path):
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="malformed JSON"):
        load_rollback_plan("bad.json", base_dir=tmp_path)


def test_load_rejects_traversal_and_absolute_paths(tmp_path: Path):
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "outside.json"
    _write_plan(outside)
    with pytest.raises(ValueError, match="traversal"):
        load_rollback_plan("../outside.json", base_dir=base)
    with pytest.raises(ValueError, match="absolute"):
        load_rollback_plan(str(outside), base_dir=base)
    link = base / "link.json"
    try:
        link.symlink_to(outside)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="escapes"):
            load_rollback_plan("link.json", base_dir=base)


def test_load_rejects_oversized_file(tmp_path: Path):
    (tmp_path / "huge.json").write_text("x" * 1_000_001, encoding="utf-8")
    with pytest.raises(ValueError, match="bytes"):
        load_rollback_plan("huge.json", base_dir=tmp_path)


def test_load_rejects_generic_owner(tmp_path: Path):
    for owner in ("", "human", "owner", "admin", "auto", "system"):
        _write_plan(tmp_path / "plan.json", owner=owner)
        with pytest.raises(ValueError, match="owner"):
            load_rollback_plan("plan.json", base_dir=tmp_path)


def test_load_rejects_secret_looking_fields(tmp_path: Path):
    _write_plan(tmp_path / "plan.json", api_key="abc")
    with pytest.raises(ValueError, match="secret"):
        load_rollback_plan("plan.json", base_dir=tmp_path)
    _write_plan(tmp_path / "plan.json", plan_id="sk-leak")
    with pytest.raises(ValueError, match="secret"):
        load_rollback_plan("plan.json", base_dir=tmp_path)


def test_load_rejects_unknown_key_and_bad_steps(tmp_path: Path):
    _write_plan(tmp_path / "plan.json", bogus="x")
    with pytest.raises(ValueError, match="unknown"):
        load_rollback_plan("plan.json", base_dir=tmp_path)
    _write_plan(tmp_path / "plan.json", steps=[])
    with pytest.raises(ValueError, match="steps"):
        load_rollback_plan("plan.json", base_dir=tmp_path)
    _write_plan(tmp_path / "plan.json", steps="not-a-list")
    with pytest.raises(ValueError, match="steps"):
        load_rollback_plan("plan.json", base_dir=tmp_path)


def test_validate_prod_plan_requires_rehearsal():
    plan = RollbackPlan(plan_id="p", target="production", owner="alice", steps=("s1",))
    ok, reasons = validate_rollback_plan(plan)
    assert ok is False
    assert any("rehearsed_at" in reason for reason in reasons)
    assert any("verified" in reason for reason in reasons)
    before = plan.model_dump()
    validate_rollback_plan(plan)
    assert plan.model_dump() == before


def test_validate_non_prod_plan_ok():
    plan = RollbackPlan(plan_id="p", target="staging", owner="alice", steps=("s1",))
    assert validate_rollback_plan(plan) == (True, ())


def test_validate_prod_plan_ok_after_rehearsal():
    plan = RollbackPlan(
        plan_id="p",
        target="prod",
        owner="alice",
        steps=("s1",),
        rehearsed_at="2026-01-01T00:00:00Z",
        verified=True,
    )
    assert validate_rollback_plan(plan) == (True, ())


def test_mark_rehearsed_then_valid(tmp_path: Path):
    _write_plan(tmp_path / "plan.json", target="production")
    plan = load_rollback_plan("plan.json", base_dir=tmp_path)
    assert validate_rollback_plan(plan)[0] is False
    rehearsed = mark_rehearsed(plan, "evidence://rehearsal-2026", at="2026-01-01T00:00:00Z")
    assert rehearsed.rehearsed_at == "2026-01-01T00:00:00Z"
    assert rehearsed.verified is True
    assert plan.verified is False
    assert plan.rehearsed_at == ""
    assert validate_rollback_plan(rehearsed) == (True, ())


def test_mark_rehearsed_rejects_empty_and_generic_evidence():
    plan = RollbackPlan(plan_id="p", target="prod", owner="alice", steps=("s1",))
    for evidence in ("", "   ", "auto"):
        with pytest.raises(ValueError, match="evidence"):
            mark_rehearsed(plan, evidence, at="2026-01-01T00:00:00Z")
    assert plan.verified is False
    assert plan.rehearsed_at == ""


def test_source_has_no_process_execution():
    source = (Path(__file__).resolve().parents[1] / "src/agency/forge/rollback_plan.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


def test_model_is_frozen_extra_forbid_and_bounded():
    plan = RollbackPlan(plan_id="p", target="staging", owner="alice", steps=("s1",))
    with pytest.raises(ValidationError):
        plan.owner = "bob"
    with pytest.raises(ValidationError):
        RollbackPlan(plan_id="p", target="s", owner="a", steps=("s",), bogus=1)
    with pytest.raises(ValidationError):
        RollbackPlan(plan_id="p", target="s", owner="a", steps=())
    with pytest.raises(ValidationError):
        RollbackPlan(plan_id="p", target="s", owner="a", steps=("x" * 201,))


# TESTS_END
