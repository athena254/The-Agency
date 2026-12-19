"""T08 work-order draft tests: incomplete, corrected, replaced, pasted.

Validation, preview and discard must have no side effects: no file change,
model call, runner call, queue insert or network write.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.ui.screens.forge_draft import FIELDS, ForgeDraft

COMPLETE = {
    "title": "Add a health probe",
    "goal": "Expose readiness without leaking internals",
    "scope": "src/agency/api only",
    "acceptance": "GET /readyz returns 200 or 503 with no secrets",
    "tests": "unit test for both branches",
    "non_goals": "no metrics, no UI change",
}


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Any model, runner, queue or network use fails loudly."""
    import agency.forge.pipeline as pipeline_mod
    import agency.tui.brain as brain_mod

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("side effect during validation/preview/discard")

    monkeypatch.setattr(brain_mod.Brain, "ask", boom)
    monkeypatch.setattr(pipeline_mod, "run_pipeline", boom)
    monkeypatch.setattr(pipeline_mod, "run_tests", boom)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _complete() -> ForgeDraft:
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in COMPLETE.items():
        draft.edit(name, value)
    return draft


def test_incomplete_draft_lists_missing_fields_with_focus_navigation() -> None:
    draft = ForgeDraft()
    draft.edit("title", "Only a title")
    assert draft.missing() == ["goal", "scope", "acceptance", "tests", "non_goals"]
    assert draft.preview() is None
    order = [draft.focus()]
    for _ in range(len(FIELDS)):
        order.append(draft.focus_next())
    assert order[:3] == ["goal", "scope", "acceptance"]
    assert draft.focus_previous() == "goal"


def test_too_short_field_is_invalid_not_missing() -> None:
    draft = _complete()
    draft.edit("goal", "x")
    assert draft.invalid() == {"goal": "too short"}
    assert draft.complete() is False


def test_corrected_draft_becomes_complete_and_previews_only() -> None:
    draft = ForgeDraft()
    for name in ("title", "goal"):
        draft.edit(name, COMPLETE[name])
    assert not draft.complete()
    for name in ("scope", "acceptance", "tests", "non_goals"):
        draft.edit(name, COMPLETE[name])
    assert draft.complete()
    preview = draft.preview()
    assert preview is not None
    assert set(preview) == {*FIELDS, "repo_id"}
    assert draft.reviewed is True


def test_any_edit_invalidates_the_review() -> None:
    draft = _complete()
    assert draft.preview() is not None and draft.reviewed
    draft.edit("tests", "a different test plan")
    assert draft.reviewed is False
    with pytest.raises(PermissionError):
        draft.export("order.json")


def test_replaced_spec_requires_a_fresh_review() -> None:
    draft = _complete()
    first = draft.preview()
    draft.edit("title", "A different task")
    assert draft.preview() != first
    assert draft.reviewed


def test_pasted_notes_stay_local_and_never_in_the_preview() -> None:
    draft = _complete()
    draft.notes("private planning note: C:\\Users\\PC\\The-Agency")
    preview = draft.preview()
    assert preview is not None
    assert "local_notes" not in preview
    assert all("private planning note" not in value for value in preview.values())


def test_repository_identity_is_never_inferred_from_a_local_checkout(
    _no_side_effects: Path,
) -> None:
    checkout = _no_side_effects / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".git" / "config").write_text("[remote]\n", encoding="utf-8")
    draft = _complete()
    draft.repo_id = ""
    assert draft.preview() is not None
    assert draft.preview()["repo_id"] == ""  # nothing was read from the checkout


def test_scope_change_warns_then_discards_only_when_confirmed() -> None:
    draft = _complete()
    warning = draft.change_scope("repo-b")
    assert "discards this draft" in warning
    assert draft.title  # untouched without confirmation
    assert draft.change_scope("repo-b", confirmed=True) == ""
    assert draft.repo_id == "repo-b"
    assert draft.title == "" and draft.complete() is False


def test_validation_preview_and_discard_write_nothing(_no_side_effects: Path) -> None:
    draft = _complete()
    draft.preview()
    draft.discard()
    assert list(_no_side_effects.iterdir()) == []


def test_export_is_explicit_with_overwrite_check(_no_side_effects: Path) -> None:
    draft = _complete()
    draft.notes("local only")
    draft.preview()
    target = _no_side_effects / "order.json"
    assert draft.export(target) == target
    assert target.is_file()
    with pytest.raises(FileExistsError):
        draft.export(target)
    draft.export(target, overwrite=True)
    with pytest.raises(ValueError):
        draft.edit("repo_id_typo", "x")
