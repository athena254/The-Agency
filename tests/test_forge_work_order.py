"""Tests for the striker work-order template (pure rendering, no LLM, no CLI)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.protected_paths import protected_paths
from agency.forge.work_order import (
    MAX_TASK_CHARS,
    MAX_WORK_ORDER_CHARS,
    WorkOrder,
    render_work_order,
)


def _order(**over):
    base = {
        "title": "Add weather lookup tool",
        "task": "Implement a weather_lookup tool with tests.",
        "repo": str(Path(__file__).resolve().parent / "scratch-repo"),
    }
    base.update(over)
    return WorkOrder(**base)


def test_render_contains_all_sections_and_acceptance_verbatim():

    text = render_work_order(
        _order(
            acceptance=["Tool registered in catalog", "2/2 tests pass"],
            test_paths=["tests/test_weather.py"],
            test_command="pytest tests/test_weather.py",
        )
    )
    for section in (
        "OBJECTIVE",
        "CONTEXT",
        "BOUNDARIES",
        "ACCEPTANCE",
        "TESTS",
        "DELIVERABLE",
        "ON_FAILURE",
        "WORK RULES",
    ):
        assert section in text, f"missing section {section}"
    assert "Tool registered in catalog" in text
    assert "2/2 tests pass" in text
    for path in protected_paths():
        assert path in text


def test_render_includes_global_work_rules():

    text = render_work_order(_order())
    assert "KISS" in text
    assert "YAGNI" in text
    assert "reuse" in text.lower()
    assert "plan" in text.lower()


def test_retry_note_only_when_failure_tail_present():

    plain = render_work_order(_order())
    assert "RETRY NOTE" not in plain
    retried = render_work_order(
        _order(attempt=2, max_attempts=3, failure_tail="AssertionError: expected 200")
    )
    assert "RETRY NOTE" in retried
    assert "attempt 2 of 3" in retried
    assert "AssertionError: expected 200" in retried


def test_each_worker_role_renders_only_its_own_approved_profile():
    # One internal Apprentice fixture and one external Striker fixture: the
    # rendered attempt carries exactly its role's approved profile, never the
    # other worker's.
    apprentice = render_work_order(_order(role="apprentice", attempt=1))
    striker = render_work_order(_order(role="striker", attempt=1))
    assert "PROFILE: forge-apprentice@1.0.0 (role=apprentice" in apprentice
    assert "forge-striker@" not in apprentice
    assert "PROFILE: forge-striker@1.0.0 (role=striker" in striker
    assert "forge-apprentice@" not in striker


def test_retry_attempt_keeps_only_its_own_profile():
    retried = render_work_order(
        _order(role="apprentice", attempt=2, max_attempts=3, failure_tail="tests=FAIL")
    )
    assert "attempt 2 of 3" in retried
    assert "PROFILE: forge-apprentice@1.0.0" in retried
    assert "forge-striker@" not in retried


def test_task_bounded_and_required():

    with pytest.raises(ValidationError):
        WorkOrder(**_order(task=""))
    with pytest.raises(ValidationError):
        WorkOrder(**_order(task="x" * (MAX_TASK_CHARS + 1)))
    with pytest.raises(ValidationError):
        WorkOrder(**_order(repo="relative/path"))


def test_same_title_prefix_in_distinct_jobs_stays_distinct(tmp_path: Path) -> None:
    title = "Add weather lookup tool to the dashboard"

    def task_id_line(text: str) -> str:
        return next(line for line in text.splitlines() if line.startswith("- task_id:"))

    first = render_work_order(
        WorkOrder(title=title, task="t", repo=str(tmp_path), job_id="job-aaa")
    )
    second = render_work_order(
        WorkOrder(title=title, task="t", repo=str(tmp_path), job_id="job-bbb")
    )
    legacy = render_work_order(WorkOrder(title=title, task="t", repo=str(tmp_path)))

    assert task_id_line(first) != task_id_line(second)
    assert task_id_line(legacy) not in (task_id_line(first), task_id_line(second))


def test_allowed_files_rendered_from_the_order():
    text = render_work_order(_order(allowed_files=["src/items.py", "tests/test_items.py"]))
    assert "ALLOWED FILES (hard):" in text
    assert "- src/items.py" in text
    assert "- tests/test_items.py" in text


def test_public_examples_rendered_bounded():
    text = render_work_order(_order(public_examples=["input 'b,a' -> output 'a,b'"]))
    assert "PUBLIC EXAMPLES" in text
    assert "input 'b,a' -> output 'a,b'" in text


def test_job_specific_forbidden_changes_add_to_boundaries():
    text = render_work_order(_order(forbidden_changes=["do not edit the deploy config"]))
    assert "BOUNDARIES (hard):" in text  # repo-wide boundaries are not replaced
    assert "FORBIDDEN CHANGES (job-specific, hard):" in text
    assert "do not edit the deploy config" in text


def test_budget_rendered_for_striker_and_apprentice():
    striker = render_work_order(_order(role="striker", tool_budget=7))
    apprentice = render_work_order(_order(role="apprentice", tool_budget=7))
    assert "tools=7" in striker
    assert "tools=7" in apprentice


def test_render_is_deterministic():
    order = _order(
        allowed_files=["src/a.py"],
        public_examples=["a -> b"],
        forbidden_changes=["no deploy"],
        tool_budget=5,
    )
    first = render_work_order(order, map_context="ranked symbols: run -> dispatch")
    second = render_work_order(order, map_context="ranked symbols: run -> dispatch")
    assert first == second
    # Stable section ordering.
    assert first.index("OBJECTIVE") < first.index("BOUNDARIES") < first.index("TESTS")


def test_render_is_bounded_with_maximum_inputs():
    order = _order(
        task="x" * MAX_TASK_CHARS,
        acceptance=tuple("a" * 200 for _ in range(50)),
        allowed_files=tuple("f" * 200 for _ in range(50)),
        public_examples=tuple("e" * 500 for _ in range(50)),
        forbidden_changes=tuple("g" * 200 for _ in range(50)),
        failure_tail="t" * 10_000,
        tool_budget=200,
    )
    text = render_work_order(order, map_context="m" * 5000)
    assert len(text) <= MAX_WORK_ORDER_CHARS


def test_secrets_and_private_answers_never_render():
    text = render_work_order(
        _order(
            public_examples=["sk-abcdefghijklmnop1234", "holdout: test_add_hidden expects 42"],
            forbidden_changes=["change .factory/holdout/test_hidden.py"],
            failure_tail="token=sk-zzzzzzzzzzzzzzzzzzzz",
            tool_budget=7,
        ),
        map_context="private answer: the hidden test expects 42",
    )
    assert "sk-abcdefghijklmnop1234" not in text
    assert "sk-zzzzzzzzzzzzzzzzzzzz" not in text
    assert "test_add_hidden" not in text
    assert "the hidden test expects 42" not in text


def test_render_includes_edit_guidance():
    text = render_work_order(_order())
    assert "Split large writes into small edits" in text
    assert "Verify each resulting file" in text
