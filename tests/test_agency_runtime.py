"""Offline startup and role checks used by Forge's Agency maintenance profile."""

import platform
from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.agents.skill_mixin import SkillAwareAgent
from agency.butler.knowledge import select_knowledge
from agency.forge.agency_maintenance import is_agency, suite_paths, worker_brief
from agency.system_knowledge import BUTLER_ANSWERS, runtime_context


def test_agency_boot_and_role_context():
    from agency.orchestrator import AgencyOrchestrator

    runtime = AgencyOrchestrator(memory_db_path=":memory:")
    context = runtime._system_context("Explain your system", {}, channel="test")
    assert "You are the Butler module" not in context
    assert "Workboard" in context and "Agent Factory" in context
    assert "Python " + platform.python_version() in context
    assert "Forge" in SkillAwareAgent().with_skills("Research")
    role = runtime_context(SimpleNamespace(name="Auditor", domain="security"))
    assert "Auditor" in role and "security" in role
    assert "grants no tools" in role


def test_butler_understands_its_organization():
    assert "Workboard" in BUTLER_ANSWERS["what is the agency"]
    assert "Blacksmith" in BUTLER_ANSWERS["what is the forge"]
    assert "Blacksmith" in select_knowledge("What do Blacksmith and Strikers do?")
    assert "AGENCY_OVERVIEW" in select_knowledge("What system are you running on?")


def test_agency_work_order_and_test_selection(tmp_path):
    root = Path(__file__).resolve().parents[1]
    assert is_agency(root) and not is_agency(tmp_path)
    assert worker_brief(tmp_path, "test") == "test"
    assert "Never read secrets" in worker_brief(root, "test")
    paths = suite_paths("core", ["src/agency/butler/service.py", "tests/test_example.py"])
    assert "tests/test_example.py" in paths and "tests/test_butler_knowledge.py" in paths
    assert "tests/test_agency_runtime.py" in paths


@pytest.mark.parametrize(
    ("code", "data", "reason"),
    [
        (124, "", "timeout"),
        (1, '{"type":"error","error":{"data":{"statusCode":429}}}', "quota"),
        (1, '{"type":"error","error":{"status":403}}', ""),
        (1, '{"type":"text","part":{"text":"429 quota"}}', ""),
        (0, '{"type":"error","error":{"status":429}}', ""),
    ],
)
def test_worker_errors_are_structured(code, data, reason):
    from agency.forge.worker_command import worker_failure

    assert worker_failure(code, data) == reason
