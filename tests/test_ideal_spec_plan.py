"""Strict-TDD tests for Phase 1b task-wave plan reader (spec_plan.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.spec_plan import (
    PlanBundle,
    TaskWave,
    parse_task_tags,
    read_task_waves,
    validate_task_graph,
)


def _write_tasks(repo: Path, text: str) -> None:
    path = repo / "specs" / "auth" / "tasks.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


VALID_GRAPH = (
    "## Wave 1: Storage\n"
    "- write schema [id=T1] [paths=src/store.py] [test=tests/test_store.py]\n"
    "- seed data [id=T2] [depends=T1] [paths=src/seed.py] [test=tests/test_seed.py]\n"
    "\n"
    "## Wave 2: API\n"
    "- build endpoint [id=T3] [depends=T2] [paths=src/api.py] [test=tests/test_api.py]\n"
)


def test_valid_task_graph_passes(tmp_path: Path) -> None:
    _write_tasks(tmp_path, VALID_GRAPH)

    report = validate_task_graph(read_task_waves(tmp_path, "auth"))

    assert report.gate == "PASS", report.findings
    assert report.cycles == ()
    assert report.missing_prerequisites == ()
    assert report.overlapping_paths == ()
    assert report.untestable == ()
    assert [node.task_id for node in report.nodes] == ["T1", "T2", "T3"]
    assert report.nodes[1].depends_on == ("T1",)


def test_two_node_cycle_is_blocked(tmp_path: Path) -> None:
    _write_tasks(
        tmp_path,
        "## Wave 1: X\n- a [id=T1] [depends=T2] [test=t1]\n- b [id=T2] [depends=T1] [test=t2]\n",
    )

    report = validate_task_graph(read_task_waves(tmp_path, "auth"))

    assert report.gate == "FAIL"
    assert report.cycles
    assert {"T1", "T2"} <= set(report.cycles[0])


def test_missing_prerequisite_is_blocked(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: X\n- a [id=T1] [depends=T9] [test=t1]\n")

    report = validate_task_graph(read_task_waves(tmp_path, "auth"))

    assert report.gate == "FAIL"
    assert report.missing_prerequisites == ("T9",)


def test_same_wave_overlapping_paths_are_blocked(tmp_path: Path) -> None:
    _write_tasks(
        tmp_path,
        "## Wave 1: X\n"
        "- a [id=T1] [paths=src/shared.py] [test=t1]\n"
        "- b [id=T2] [paths=src/shared.py] [test=t2]\n",
    )

    report = validate_task_graph(read_task_waves(tmp_path, "auth"))

    assert report.gate == "FAIL"
    assert report.overlapping_paths
    assert "src/shared.py" in report.overlapping_paths[0]


def test_untestable_task_is_blocked(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: X\n- a [id=T1]\n")

    report = validate_task_graph(read_task_waves(tmp_path, "auth"))

    assert report.gate == "FAIL"
    assert report.untestable == ("T1",)


def test_plain_legacy_tasks_still_parse(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: Foundation\n- first task\n- second task\n")

    bundle = read_task_waves(tmp_path, "auth")

    assert bundle.waves[0].tasks == ["first task", "second task"]
    report = validate_task_graph(bundle)
    assert report.nodes[0].text == "first task"
    assert report.nodes[0].task_id == "w1-1"


def test_tags_are_bounded_and_parsed() -> None:
    text, tags = parse_task_tags("do the thing [id=T1] [depends=T0,T2] [paths=a.py,b/c.py]")
    assert text == "do the thing"
    assert tags == {"id": "T1", "depends": "T0,T2", "paths": "a.py,b/c.py"}


def test_two_waves_parse_into_ordered_task_waves(tmp_path: Path) -> None:
    tasks_md = tmp_path / "specs" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True)
    tasks_md.write_text(
        "## Wave 1: Foundation\n"
        "- write the schema\n"
        "- add the model\n"
        "\n"
        "## Wave 2: Delivery\n"
        "* build the endpoint\n"
        "* add the test\n",
        encoding="utf-8",
    )

    bundle = read_task_waves(tmp_path, "auth")

    assert bundle.feature == "auth"
    assert [w.index for w in bundle.waves] == [1, 2]
    assert [w.title for w in bundle.waves] == ["Foundation", "Delivery"]
    assert bundle.waves[0].tasks == ["write the schema", "add the model"]
    assert bundle.waves[1].tasks == ["build the endpoint", "add the test"]


def test_prose_between_bullets_is_skipped_and_noted(tmp_path: Path) -> None:
    tasks_md = tmp_path / "specs" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True)
    tasks_md.write_text(
        "## Wave 1: Foundation\n"
        "- first task\n"
        "This paragraph explains the design but is not a task.\n"
        "- second task\n",
        encoding="utf-8",
    )

    bundle = read_task_waves(tmp_path, "auth")

    assert bundle.waves[0].tasks == ["first task", "second task"]
    assert any("skipped" in c.lower() for c in bundle.caveats)
    assert all("explains the design" not in t for t in bundle.waves[0].tasks)


def test_missing_file_raises_value_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        read_task_waves(tmp_path, "auth")


def test_no_valid_headings_raises_value_error(tmp_path: Path) -> None:
    tasks_md = tmp_path / "specs" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True)
    tasks_md.write_text("# Tasks\nJust prose, no waves here.\n", encoding="utf-8")

    with pytest.raises(ValueError):
        read_task_waves(tmp_path, "auth")


def test_empty_file_raises_value_error(tmp_path: Path) -> None:
    tasks_md = tmp_path / "specs" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True)
    tasks_md.write_text("", encoding="utf-8")

    with pytest.raises(ValueError):
        read_task_waves(tmp_path, "auth")


def _write_tasks(tmp_path: Path, body: str) -> None:
    tasks_md = tmp_path / "specs" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True, exist_ok=True)
    tasks_md.write_text(body, encoding="utf-8")


def test_duplicate_wave_indices_raise_value_error(tmp_path: Path) -> None:
    _write_tasks(
        tmp_path,
        "## Wave 1: One\n- a\n\n## Wave 1: Two\n- b\n",
    )

    with pytest.raises(ValueError):
        read_task_waves(tmp_path, "auth")


def test_out_of_order_wave_indices_raise_value_error(tmp_path: Path) -> None:
    _write_tasks(
        tmp_path,
        "## Wave 2: Two\n- b\n\n## Wave 1: One\n- a\n",
    )

    with pytest.raises(ValueError):
        read_task_waves(tmp_path, "auth")


def test_empty_wave_raises_value_error(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: Empty\n## Wave 2: Filled\n- a\n")

    with pytest.raises(ValueError, match="zero tasks"):
        read_task_waves(tmp_path, "auth")


@pytest.mark.parametrize(
    "feature",
    ["../evil", "a/b", "..", ".", "", "x" * 65, "with.dot", "a\\b"],
)
def test_invalid_feature_name_raises_value_error(tmp_path: Path, feature: str) -> None:
    with pytest.raises(ValueError, match="feature"):
        read_task_waves(tmp_path, feature)


def test_traversal_does_not_read_outside_spec_root(tmp_path: Path) -> None:
    # Plant a valid tasks.md at the would-be traversal target. Validation must
    # reject the name rather than silently parsing this out-of-root file.
    outside = tmp_path / "evil" / "tasks.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("## Wave 1: Escape\n- should never be read\n", encoding="utf-8")

    with pytest.raises(ValueError, match="feature"):
        read_task_waves(tmp_path, "../evil")


def test_spec_plan_source_has_no_forbidden_calls() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "src" / "agency" / "forge" / "spec_plan.py"
    ).read_text(encoding="utf-8")
    for token in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert token not in source, f"forbidden token present: {token}"


def test_overlong_task_line_raises_value_error(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: Long\n- " + "x" * 201 + "\n")

    with pytest.raises(ValueError, match="exceeds"):
        read_task_waves(tmp_path, "auth")


def test_oversized_file_raises_value_error(tmp_path: Path) -> None:
    _write_tasks(tmp_path, "## Wave 1: Big\n- ok\n" + "prose " * 200_000)

    with pytest.raises(ValueError, match="exceeds"):
        read_task_waves(tmp_path, "auth")


def test_models_are_frozen_forbid_extras_and_enforce_bounds() -> None:
    valid = TaskWave(index=1, title="One", tasks=["a"])
    with pytest.raises(ValidationError):
        TaskWave(index=0, title="One", tasks=["a"])
    with pytest.raises(ValidationError):
        TaskWave(index=1, title="One", tasks=["a"] * 51)
    with pytest.raises(ValidationError):
        TaskWave(index=1, title="One", tasks=["x" * 201])
    with pytest.raises(ValidationError):
        TaskWave(index=1, title="One", tasks=["a"], bogus="x")
    with pytest.raises(ValidationError):
        valid.title = "changed"
    wave = TaskWave(index=1, title="One", tasks=["a"])
    with pytest.raises(ValidationError):
        PlanBundle(feature="f", waves=[wave] * 21, source="s")
    with pytest.raises(ValidationError):
        PlanBundle(feature="f", waves=[], source="s", bogus="x")


def test_source_is_relative_path_string_and_h3_headings_work(tmp_path: Path) -> None:
    tasks_md = tmp_path / "custom" / "auth" / "tasks.md"
    tasks_md.parent.mkdir(parents=True)
    tasks_md.write_text("### Wave 3: Third\n- a task\n", encoding="utf-8")

    bundle = read_task_waves(tmp_path, "auth", spec_root="custom")

    assert bundle.source == "custom/auth/tasks.md"
    assert bundle.waves[0].index == 3
    assert bundle.waves[0].title == "Third"
    assert bundle.waves[0].tasks == ["a task"]
