"""Strict-TDD tests for Phase 1a spec gate (spec_gate.py)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.spec_gate import (
    MAX_REQUEST_CHARS,
    SpecBundle,
    check_coverage,
    check_done_criteria,
    check_spec_gate,
    critique_prd,
    freeze_spec,
    read_prd,
    review_architecture,
    review_prd,
)

REQUIRED = ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md")

COMPLETE_PRD = """# PRD - shopping list

## Goals
- A single-page shopping list.

## Non-goals
- No accounts.

## Acceptance
- Add and remove items.

## Open questions
- none
"""


def _write_prd(repo: Path, feature: str, text: str) -> Path:
    path = repo / "specs" / feature / "PRD.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_spec(
    repo: Path,
    feature: str,
    *,
    files: tuple[str, ...] = REQUIRED,
    holdout: bool = True,
) -> None:
    spec_dir = repo / "specs" / feature
    spec_dir.mkdir(parents=True, exist_ok=True)
    for name in files:
        (spec_dir / name).write_text(f"# {name}\n", encoding="utf-8")
    if holdout:
        hd = repo / ".factory" / "holdout"
        hd.mkdir(parents=True, exist_ok=True)
        (hd / f"test_{feature}_hidden.py").write_text("# held out\n", encoding="utf-8")


def test_complete_spec_passes(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feature_one")

    bundle = check_spec_gate(tmp_path, "feature_one")

    assert bundle.complete is True
    assert bundle.feature == "feature_one"
    assert all(bundle.required_files.values())
    assert len(bundle.heldout_paths) >= 1
    assert bundle.reasons == []


@pytest.mark.parametrize("empty_name", REQUIRED)
def test_empty_file_makes_incomplete(tmp_path: Path, empty_name: str) -> None:
    _write_spec(tmp_path, "feat")
    (tmp_path / "specs" / "feat" / empty_name).write_text("   \n", encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert empty_name in " ".join(bundle.reasons)


def test_oversized_file_makes_incomplete(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat")
    (tmp_path / "specs" / "feat" / "PRD.md").write_text("x" * 1_000_001, encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert "PRD.md" in " ".join(bundle.reasons)


@pytest.mark.parametrize("bad", ["../x", "a/b", ".", "..", "a\\b", "", "x" * 65])
def test_invalid_feature_name_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        check_spec_gate(tmp_path, bad)


def test_missing_repo_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        check_spec_gate(tmp_path / "does_not_exist", "feat")


def test_non_directory_repo_raises(tmp_path: Path) -> None:
    a_file = tmp_path / "not_a_dir.txt"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        check_spec_gate(a_file, "feat")


def test_holdout_list_is_bounded(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat", holdout=False)
    hd = tmp_path / ".factory" / "holdout"
    hd.mkdir(parents=True, exist_ok=True)
    for i in range(25):
        (hd / f"test_feat_{i}.py").write_text("# h", encoding="utf-8")

    bundle = check_spec_gate(tmp_path, "feat")

    assert len(bundle.heldout_paths) <= 20
    assert bundle.complete is True


@pytest.mark.parametrize("missing", REQUIRED)
def test_missing_file_makes_incomplete(tmp_path: Path, missing: str) -> None:
    files = tuple(n for n in REQUIRED if n != missing)
    _write_spec(tmp_path, "feat", files=files)

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert bundle.required_files[missing] is False
    assert missing in " ".join(bundle.reasons)


def test_no_holdout_makes_incomplete(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat", holdout=False)

    bundle = check_spec_gate(tmp_path, "feat")

    assert bundle.complete is False
    assert any("holdout" in reason for reason in bundle.reasons)


def test_prd_missing_sections_yield_draft_questions(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", "# PRD\n\n## Goals\n- a shopping list\n")

    report = read_prd(tmp_path, "feat", "build a shopping list app")

    assert report.gate == "FAIL"
    joined = " ".join(report.questions).lower()
    assert "non-goals" in joined
    assert "acceptance" in joined
    assert "open questions" in joined


def test_complete_prd_has_no_questions(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)

    report = read_prd(tmp_path, "feat", "build a shopping list app")

    assert report.questions == ()
    assert report.gate == "PASS"
    assert report.goals == ("A single-page shopping list.",)
    assert report.non_goals == ("No accounts.",)
    assert report.acceptance == ("Add and remove items.",)
    assert report.open_decisions == ()
    assert len(report.source_revision) == 64
    assert report.original_request == "build a shopping list app"


def test_prd_is_never_rewritten(tmp_path: Path) -> None:
    path = _write_prd(tmp_path, "feat", COMPLETE_PRD)
    before = path.read_bytes()

    read_prd(tmp_path, "feat", "build it")

    assert path.read_bytes() == before


def test_open_decision_becomes_a_question(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD.replace("- none", "- Should it sync across devices?"))

    report = read_prd(tmp_path, "feat", "build it")

    assert any("sync across devices" in question for question in report.questions)
    assert report.gate == "FAIL"


def test_source_revision_binds_request_and_prd(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)

    first = read_prd(tmp_path, "feat", "build it")
    second = read_prd(tmp_path, "feat", "build it differently")

    assert first.source_revision != second.source_revision


def test_missing_prd_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="PRD.md"):
        read_prd(tmp_path, "feat", "build it")


def test_request_is_bounded(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)
    with pytest.raises(ValueError, match="request"):
        read_prd(tmp_path, "feat", "x" * (MAX_REQUEST_CHARS + 1))


SERVER_PRD = COMPLETE_PRD.replace(
    "- A single-page shopping list.",
    "- A single-page shopping list served by the backend API.",
)
OFFLINE_PRD = COMPLETE_PRD.replace(
    "- A single-page shopping list.",
    "- A single-page shopping list that works offline with no server.",
)


def test_offline_request_vs_server_prd_fails_with_counterexample(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", SERVER_PRD)

    review = review_prd(tmp_path, "feat", "build a shopping list that works offline")

    assert review.critic.gate == "FAIL"
    assert review.gate == "FAIL"
    assert review.critic.counterexamples
    assert "offline" in review.critic.counterexamples[0].lower()
    assert review.critic.resolution
    challenge = (tmp_path / "specs" / "feat" / "challenge.md").read_text(encoding="utf-8")
    assert "Assumptions" in challenge
    assert "Counterexamples" in challenge
    assert "Resolution" in challenge
    assert review.ownership.original_request in challenge
    assert review.ownership.source_revision in challenge


def test_matching_prd_passes(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", OFFLINE_PRD)

    review = review_prd(tmp_path, "feat", "build a shopping list that works offline")

    assert review.critic.gate == "PASS"
    assert review.critic.counterexamples == ()
    assert review.reapproval_required is False
    assert review.gate == "PASS"


def test_critic_is_pure_and_deterministic() -> None:
    first = critique_prd(SERVER_PRD, "works offline")
    second = critique_prd(SERVER_PRD, "works offline")
    assert first == second
    assert first.gate == "FAIL"


def test_changed_prd_revision_requires_reapproval(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)

    review = review_prd(tmp_path, "feat", "build it", approved_revision="f" * 64)

    assert review.reapproval_required is True
    assert "prd_revision_changed" in review.reapproval_reasons
    assert review.gate != "PASS"


def test_high_risk_spec_requires_reapproval_even_unchanged(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)
    revision = read_prd(tmp_path, "feat", "build it").source_revision

    review = review_prd(tmp_path, "feat", "build it", approved_revision=revision, high_risk=True)

    assert review.reapproval_required is True
    assert "high_risk_spec" in review.reapproval_reasons
    assert review.gate != "PASS"


def test_owner_challenge_content_preserved(tmp_path: Path) -> None:
    _write_prd(tmp_path, "feat", COMPLETE_PRD)
    challenge = tmp_path / "specs" / "feat" / "challenge.md"
    owner = "# Owner challenge\n\nOwner note stays.\n"
    challenge.write_text(owner, encoding="utf-8")

    review_prd(tmp_path, "feat", "build it")

    text = challenge.read_text(encoding="utf-8")
    assert text.startswith(owner)
    assert "forge-critic:begin" in text


COMPLETE_ARCH = """# Architecture

## Requirements
- R1: user can add an item
- R2: user can remove an item

## Trace
- R1: ui=add item page; types=Item; modules=items.ts; call_flow=POST /items; storage=items table; error=400 on empty; accessibility=labeled input; performance=100ms; reversal=delete item
- R2: api=DELETE /items/{id}; types=Item; modules=items.ts; call_flow=removeItem; storage=items table; error=404 unknown

## Privacy
- No PII stored.

## Trust boundaries
- Browser to API.

## Abuse cases
- Item spam is bounded.

## Decision rationale
- SQLite because it is local-only.

## Unresolved trade-offs
- Offline sync vs last-write-wins is undecided.
"""


def _write_arch(repo: Path, feature: str, text: str) -> Path:
    path = repo / "specs" / feature / "architecture.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _without_arch_section(text: str, name: str) -> str:
    return re.sub(rf"^## {re.escape(name)}\n(?:.*\n)*?(?=^## |\Z)", "", text, flags=re.MULTILINE)


def test_complete_architecture_traces_every_requirement(tmp_path: Path) -> None:
    _write_arch(tmp_path, "feat", COMPLETE_ARCH)

    review = review_architecture(tmp_path, "feat")

    assert review.gate == "PASS", review.findings
    assert [row.requirement_id for row in review.requirements] == ["R1", "R2"]
    dims = dict(review.requirements[0].dimensions)
    assert dims["ui_journey"] == "add item page"
    assert dims["storage"] == "items table"
    assert dims["accessibility"] == "labeled input"
    assert review.privacy == "No PII stored."
    assert review.trust_boundaries == "Browser to API."
    assert review.abuse_cases == "Item spam is bounded."
    assert review.decision_rationale == "SQLite because it is local-only."


def test_untraced_requirement_is_a_finding(tmp_path: Path) -> None:
    _write_arch(tmp_path, "feat", COMPLETE_ARCH.replace("- R2: api=", "- RX: api="))

    review = review_architecture(tmp_path, "feat")

    assert review.gate == "FAIL"
    assert any("untraced requirement" in finding and "R2" in finding for finding in review.findings)


@pytest.mark.parametrize(
    ("section", "needle"),
    [
        ("Privacy", "privacy"),
        ("Trust boundaries", "trust boundar"),
        ("Abuse cases", "abuse"),
        ("Decision rationale", "rationale"),
    ],
)
def test_missing_cross_cutting_section_is_named(tmp_path: Path, section: str, needle: str) -> None:
    _write_arch(tmp_path, "feat", _without_arch_section(COMPLETE_ARCH, section))

    review = review_architecture(tmp_path, "feat")

    assert review.gate == "FAIL"
    assert any(needle in finding.lower() for finding in review.findings)


def test_unresolved_trade_off_is_surfaced_not_resolved(tmp_path: Path) -> None:
    _write_arch(tmp_path, "feat", COMPLETE_ARCH)

    review = review_architecture(tmp_path, "feat")

    assert review.trade_offs == ("Offline sync vs last-write-wins is undecided.",)


def test_missing_architecture_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="architecture.md"):
        review_architecture(tmp_path, "feat")


def test_placeholder_architecture_fails_closed(tmp_path: Path) -> None:
    _write_arch(tmp_path, "feat", "# Architecture\n\n## Requirements\n- TBD\n\n## Trace\n- TBD\n")

    review = review_architecture(tmp_path, "feat")

    assert review.gate == "FAIL"
    assert review.requirements == ()


def test_architecture_fields_are_bounded(tmp_path: Path) -> None:
    long = "x" * 500
    _write_arch(
        tmp_path,
        "feat",
        COMPLETE_ARCH + f"\n## Trace\n- R1: types={long}; storage={long}\n",
    )
    # Duplicate trace rows: the first row for an id wins.
    review = review_architecture(tmp_path, "feat")
    for row in review.requirements:
        assert len(row.requirement) <= 200
        for _key, value in row.dimensions:
            assert len(value) <= 200
    assert all(len(finding) <= 200 for finding in review.findings)


COMPLETE_COVERAGE = """# Coverage

- R1: public=tests/test_items.py; evaluator=holdout/test_items_hidden.py
- R2: public=tests/test_api.py; evaluator=holdout/test_api_hidden.py
"""


def _write_coverage(repo: Path, feature: str, text: str) -> Path:
    path = repo / "specs" / feature / "coverage.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _spec_with_architecture(repo: Path, feature: str) -> None:
    _write_spec(repo, feature)
    _write_arch(repo, feature, COMPLETE_ARCH)


def test_coverage_all_requirements_linked_passes(tmp_path: Path) -> None:
    _spec_with_architecture(tmp_path, "feat")
    _write_coverage(tmp_path, "feat", COMPLETE_COVERAGE)

    report = check_coverage(tmp_path, "feat")

    assert report.gate == "PASS", report.findings
    assert [entry.requirement_id for entry in report.entries] == ["R1", "R2"]
    assert report.uncovered == ()
    assert report.entries[0].public_checks == ("tests/test_items.py",)
    assert report.entries[0].evaluator_refs == ("holdout/test_items_hidden.py",)


def test_all_files_present_but_uncovered_requirement_fails(tmp_path: Path) -> None:
    _spec_with_architecture(tmp_path, "feat")
    _write_coverage(
        tmp_path, "feat", "- R1: public=tests/test_items.py; evaluator=holdout/items.py\n"
    )

    # Filenames are not enough: the spec gate is complete, coverage is not.
    assert check_spec_gate(tmp_path, "feat").complete is True
    report = check_coverage(tmp_path, "feat")

    assert report.gate == "FAIL"
    assert report.uncovered == ("R2",)
    assert any("R2" in finding for finding in report.findings)


def test_missing_evaluator_reference_fails(tmp_path: Path) -> None:
    _spec_with_architecture(tmp_path, "feat")
    _write_coverage(
        tmp_path,
        "feat",
        "- R1: public=tests/test_items.py\n"
        "- R2: public=tests/test_api.py; evaluator=holdout/test_api_hidden.py\n",
    )

    report = check_coverage(tmp_path, "feat")

    assert report.gate == "FAIL"
    assert any("R1" in finding and "evaluator" in finding for finding in report.findings)


def test_freeze_unchanged_passes(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat")
    frozen = freeze_spec(tmp_path, "feat", test_recipe="python -m pytest -q")

    again = freeze_spec(
        tmp_path, "feat", test_recipe="python -m pytest -q", reviewed_revision=frozen.revision
    )

    assert len(frozen.revision) == 64
    assert [f.path for f in frozen.files] == list(REQUIRED)
    assert again.reapproval_required is False
    assert again.gate == "PASS"


def test_post_freeze_change_requires_reapproval(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat")
    frozen = freeze_spec(tmp_path, "feat", test_recipe="python -m pytest -q")
    prd = tmp_path / "specs" / "feat" / "PRD.md"
    prd.write_bytes(prd.read_bytes() + b"x")

    changed = freeze_spec(
        tmp_path, "feat", test_recipe="python -m pytest -q", reviewed_revision=frozen.revision
    )

    assert changed.revision != frozen.revision
    assert changed.reapproval_required is True
    assert changed.gate == "FAIL"
    assert any("reapproval" in finding.lower() for finding in changed.findings)


def test_test_recipe_is_part_of_the_revision(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat")
    first = freeze_spec(tmp_path, "feat", test_recipe="python -m pytest -q")
    second = freeze_spec(tmp_path, "feat", test_recipe="python -m pytest -q --slow")
    assert first.test_recipe_sha256 != second.test_recipe_sha256
    assert first.revision != second.revision


DONE_SPEC = (
    "build a widget\nscope: add a widget parser\nacceptance: parsing 'a,b' returns ['a', 'b']\n"
)


def test_done_missing_scope_names_it() -> None:
    report = check_done_criteria("add a widget\nacceptance: parsing 'a,b' returns ['a', 'b']\n")
    assert report.missing == ("scope",)
    assert report.gate == "FAIL"


def test_done_non_measurable_acceptance_names_it() -> None:
    report = check_done_criteria("add a widget\nscope: widget parser\nacceptance: works well\n")
    assert report.missing == ("measurable acceptance example",)
    assert report.gate == "FAIL"


def test_done_complete_spec_has_no_missing_items() -> None:
    report = check_done_criteria(DONE_SPEC)
    assert report.change_kind == "general"
    assert report.missing == ()
    assert report.gate == "PASS"


def test_done_ui_task_needs_a_visible_user_journey() -> None:
    request = (
        "build a settings page\nscope: settings screen\nacceptance: clicking Save shows 'saved'\n"
    )
    report = check_done_criteria(request)
    assert report.change_kind == "ui"
    assert report.missing == ("visible user journey",)

    with_journey = check_done_criteria(
        request + "journey: open Settings, change the theme, click Save\n"
    )
    assert with_journey.missing == ()


def test_done_bug_task_needs_a_reproduction() -> None:
    report = check_done_criteria(
        "fix the crash in the parser\nscope: parser\nacceptance: parsing '' raises ValueError\n"
    )
    assert report.change_kind == "bug"
    assert report.missing == ("reproduction",)


def test_done_data_change_needs_compatibility_expectations() -> None:
    report = check_done_criteria(
        "add a column to the users table\n"
        "scope: database migration\n"
        "acceptance: old rows return a default value\n"
    )
    assert report.change_kind == "data"
    assert report.missing == ("compatibility expectations",)


def test_done_unknown_kind_still_needs_scope_and_acceptance() -> None:
    report = check_done_criteria("do something vague")
    assert report.change_kind == "general"
    assert report.missing == ("scope", "measurable acceptance example")


def test_done_rejects_empty_and_oversized_input() -> None:
    with pytest.raises(ValueError, match="request"):
        check_done_criteria("   ")
    with pytest.raises(ValueError, match="request"):
        check_done_criteria("x" * (MAX_REQUEST_CHARS + 1))


def test_spec_gate_source_has_no_forbidden_calls() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "src" / "agency" / "forge" / "spec_gate.py"
    ).read_text(encoding="utf-8")
    for token in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert token not in source, f"forbidden token present: {token}"


def test_bundle_enforces_bounds_and_is_frozen() -> None:
    base = {"feature": "feat", "required_files": {}, "complete": False, "reasons": []}
    with pytest.raises(ValidationError):
        SpecBundle(**base, heldout_paths=["p"] * 21)
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "feature": "x" * 201})
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "reasons": ["r" * 201]})
    with pytest.raises(ValidationError):
        SpecBundle(**{**base, "unexpected": 1})
    frozen = SpecBundle(**base)
    with pytest.raises((ValidationError, TypeError)):
        frozen.complete = True
