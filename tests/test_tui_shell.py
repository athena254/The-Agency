"""T02 unified shell tests: the real Textual app at three sizes.

Brain construction, pipeline and local runner calls are patched to fail on
use, so a hidden model initialization or service call cannot pass silently.
No file is written and no service is started.
"""

from __future__ import annotations

from typing import Any

import pytest

from agency.tui import shell

SIZES = [(120, 32), (80, 24), (60, 18)]


@pytest.mark.asyncio
@pytest.mark.parametrize("size", SIZES)
async def test_shell_navigation_and_back_at_every_size(size: tuple[int, int]) -> None:
    app = shell.UnifiedShell()
    async with app.run_test(size=size) as pilot:
        assert app.current == "dashboard"
        assert app.history == ()
        await pilot.press("f3")
        assert app.current == "butler"
        await pilot.press("f4")
        assert app.current == "forge"
        assert app.history == ("dashboard", "butler")
        await pilot.press("escape")
        assert app.current == "butler"
        assert app.history == ("dashboard",)
        await pilot.press("escape")
        await pilot.press("escape")  # back at the root is a no-op
        assert app.current == "dashboard"
        assert app.history == ()
        # Input focus survives navigation and can cycle away and back.
        assert app.query_one("#composer").has_focus
        await pilot.press("tab")
        await pilot.press("shift+tab")
        assert app.query_one("#composer").has_focus
    assert app.is_running is False


@pytest.mark.asyncio
async def test_shell_resize_keeps_one_composer_and_one_workspace() -> None:
    app = shell.UnifiedShell()
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.resize_terminal(60, 18)
        await pilot.resize_terminal(80, 24)
        assert len(app.query("#composer")) == 1
        assert len(app.query("#workspace")) == 1
        assert len(app.query("#workspace-bar")) == 1


@pytest.mark.asyncio
async def test_shell_never_initializes_brain_pipeline_or_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agency.forge.pipeline as pipeline_mod
    import agency.tui.brain as brain_mod

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("hidden initialization")

    monkeypatch.setattr(brain_mod.Brain, "__init__", boom)
    monkeypatch.setattr(pipeline_mod, "run_pipeline", boom)
    monkeypatch.setattr(pipeline_mod, "run_tests", boom)

    app = shell.UnifiedShell()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("f3")
        await pilot.press("f4")
        await pilot.press("escape")
        app.query_one("#composer").value = "hello"
        await pilot.press("enter")
        assert app.staged[app.current] == ["hello"]


@pytest.mark.asyncio
async def test_pasted_markup_and_long_paths_stay_literal() -> None:
    app = shell.UnifiedShell()
    long_path = "C:\\" + "deep\\" * 40 + "file.py"
    payload = "[bold red]not markup[/] " + long_path + " \x1b[2J"
    async with app.run_test(size=(80, 24)) as pilot:
        app.query_one("#composer").value = payload
        await pilot.press("enter")
        rendered = app.query_one("#workspace").render()
        plain = rendered.plain
        assert "[bold red]not markup[/]" in plain
        assert long_path in plain
        assert "\x1b" not in plain


def test_multiline_paste_is_staged_line_by_line_and_bounded() -> None:
    lines = shell.stage_literal([], "\x1b[31mfirst\x1b[0m\nsecond ✓\nthird")
    assert lines == ["first", "second ✓", "third"]
    bounded = shell.stage_literal([], "\n".join(str(i) for i in range(300)))
    assert len(bounded) == shell.MAX_STAGED_LINES
    assert bounded[-1] == "299"


def test_safe_text_strips_controls_and_keeps_unicode_and_newlines() -> None:
    raw = "\x1b[31mred\x1b[0m \x1b]0;title\x07ok ✓\r\nline2\tend\x00\x07\x1b[2J"
    assert shell.safe_text(raw) == "red ok ✓\nline2\tend"


def test_workspace_bar_rejects_unknown_workspace() -> None:
    with pytest.raises(ValueError):
        shell.workspace_bar("nope")


# --------------------------------------------------------------------------- #
# T05 - Butler view commands
# --------------------------------------------------------------------------- #


def _seed(app: shell.UnifiedShell) -> None:
    from agency.ui.session import ProfileRef

    app.receipts.set_profile(ProfileRef(owner="alice", workspace="w1"))
    app.receipts.admit("req-1")
    app.receipts.record_event(
        "req-1", sequence=1, kind="running", text="x", task_id="t-1", agent_name="alpha"
    )


async def _submit(pilot: Any, app: shell.UnifiedShell, text: str) -> None:
    app.query_one("#composer").value = text
    await pilot.press("enter")
    await pilot.pause()


@pytest.mark.asyncio
async def test_status_cancel_and_recent_run_as_workers() -> None:
    app = shell.UnifiedShell()
    async with app.run_test(size=(80, 24)) as pilot:
        _seed(app)
        await _submit(pilot, app, "/status req-1")
        assert any(
            "req-1" in line and "t-1" in line and "alpha" in line
            for line in app.staged["dashboard"]
        )
        await _submit(pilot, app, "/recent")
        assert any("req-1" in line for line in app.staged["dashboard"])

        await _submit(pilot, app, "/cancel req-1")
        assert any("Cancel req-1" in line and "t-1" in line for line in app.staged["dashboard"])
        assert app.receipts.cancel_calls == []  # nothing sent before confirmation
        await _submit(pilot, app, "/cancel req-1")
        assert app.receipts.cancel_calls == ["req-1"]
        assert any("Stop requested" in line for line in app.staged["dashboard"])
        # The composer is still usable while commands run.
        assert app.query_one("#composer").is_mounted


@pytest.mark.asyncio
async def test_panel_switch_never_cancels_pending_work() -> None:
    app = shell.UnifiedShell()
    async with app.run_test(size=(80, 24)) as pilot:
        _seed(app)
        await _submit(pilot, app, "/cancel req-1")  # confirmation staged
        await pilot.press("f4")
        await pilot.press("escape")
        assert app.receipts.cancel_calls == []
        assert [v.request_id for v in app.receipts.outstanding()] == ["req-1"]


@pytest.mark.asyncio
async def test_unknown_reference_is_reported_honestly() -> None:
    app = shell.UnifiedShell()
    async with app.run_test(size=(80, 24)) as pilot:
        _seed(app)
        await _submit(pilot, app, "/status nope")
        assert any("unknown request 'nope'" in line for line in app.staged["dashboard"])
        await _submit(pilot, app, "/bogus")
        assert any("unknown command" in line for line in app.staged["dashboard"])
