"""Tests for broad unscoped task guard in ``agency forge code``."""

from __future__ import annotations

from agency.cli.main import _is_broad_unscoped_task


def test_broad_unscoped_task_rejected() -> None:
    assert _is_broad_unscoped_task("Build a Minecraft game") is True
    assert _is_broad_unscoped_task("Create a todo app") is True
    assert (
        _is_broad_unscoped_task("Build a 2D platformer game with scoring and levels in Python")
        is True
    )
    assert (
        _is_broad_unscoped_task("Create a full web app with accounts, login and notifications")
        is True
    )


def test_scoped_tasks_allowed() -> None:
    assert _is_broad_unscoped_task("Fix bug in src/agency/ide/workers.py") is False
    assert _is_broad_unscoped_task("Update tests/test_ide_workers.py") is False
    assert _is_broad_unscoped_task("Fix pilot_launcher timeout on startup") is False
    assert (
        _is_broad_unscoped_task("Build a dashboard component in src/agency/ide/service.py") is False
    )
    assert (
        _is_broad_unscoped_task("Refactor the task dispatcher with a bounded retry policy") is False
    )


def test_short_tasks_allowed() -> None:
    assert _is_broad_unscoped_task("refactor") is False
    assert _is_broad_unscoped_task("fix bug") is False
    assert _is_broad_unscoped_task("add tests") is False
