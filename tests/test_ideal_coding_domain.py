"""Tests for the single coding domain agent and its reusable Forge router."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agency.agents.coding_domain import CODING_SYSTEM_PROMPT, CodingAgent
from agency.factory.default_agents import DEFAULT_AGENT_DOMAINS
from agency.forge import coding_router as router_mod
from agency.forge.coding_router import (
    APPRENTICE,
    BOUNDED,
    STRIKER,
    CodingRouter,
    CodingTask,
)


class FakeBackend:
    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[CodingTask] = []

    def run(self, task: CodingTask) -> str:
        self.calls.append(task)
        return f"ran:{self.name}"


def _task(tmp_path: Path, **kwargs: Any) -> CodingTask:
    return CodingTask(repo=tmp_path, task="do the work", **kwargs)


def test_auto_mode_routes_by_available_inputs(tmp_path) -> None:
    router = CodingRouter()
    assert (
        router.resolve(_task(tmp_path, edits=({"path": "a", "old": "x", "new": "y"},))) == BOUNDED
    )
    assert router.resolve(_task(tmp_path, command=("fake-agent",))) == STRIKER
    with pytest.raises(ValueError, match="explicit apprentice scaffolding"):
        router.resolve(_task(tmp_path))
    assert router.resolve(_task(tmp_path, mode=APPRENTICE)) == APPRENTICE


def test_explicit_mode_is_honoured_and_unknown_mode_rejected(tmp_path) -> None:
    router = CodingRouter()
    assert router.resolve(_task(tmp_path, mode=STRIKER)) == STRIKER
    with pytest.raises(ValueError, match="unknown coding mode"):
        _task(tmp_path, mode="magic")


def test_router_runs_exactly_one_backend(tmp_path) -> None:
    bounded = FakeBackend(BOUNDED)
    apprentice = FakeBackend(APPRENTICE)
    router = CodingRouter({BOUNDED: bounded, APPRENTICE: apprentice})
    result = router.run(_task(tmp_path, edits=({"path": "a"},)))
    assert result == "ran:bounded"
    assert len(bounded.calls) == 1
    assert apprentice.calls == []


def test_bounded_backend_calls_forge_run_coding_agent(tmp_path, monkeypatch) -> None:
    import agency.forge.coding_agent as ca

    seen: dict[str, Any] = {}

    def fake(repo, *, edits, **options):
        seen.update(repo=repo, edits=edits, options=options)
        return "PASS"

    monkeypatch.setattr(ca, "run_coding_agent", fake)
    result = CodingRouter().run(_task(tmp_path, edits=({"path": "a", "old": "x", "new": "y"},)))
    assert result == "PASS"
    assert seen["repo"] == tmp_path
    assert len(seen["edits"]) == 1


def test_striker_backend_calls_external_agent(tmp_path, monkeypatch) -> None:
    import agency.forge.external_agent as ea

    seen: dict[str, Any] = {}

    def fake(repo, command, task, **options):
        seen.update(repo=repo, command=command, task=task)
        return "PASS"

    monkeypatch.setattr(ea, "run_external_agent", fake)
    result = CodingRouter().run(_task(tmp_path, command=("fake", "run")))
    assert result == "PASS"
    assert seen["command"] == ["fake", "run"]
    assert seen["task"] == "do the work"


def test_apprentice_backend_calls_apprentice(tmp_path, monkeypatch) -> None:
    import agency.forge.apprentice as ap

    seen: dict[str, Any] = {}

    def fake(repo, command, task, **options):
        seen.update(repo=repo, command=command, task=task)
        return "PASS"

    monkeypatch.setattr(ap, "run_apprentice", fake)
    result = CodingRouter().run(_task(tmp_path, mode=APPRENTICE))
    assert result == "PASS"
    assert seen["task"] == "do the work"


def test_coding_agent_is_a_domain_agent_and_delegates_once(tmp_path) -> None:
    backend = FakeBackend(BOUNDED)
    agent = CodingAgent(
        workspace=tmp_path,
        router=CodingRouter({BOUNDED: backend, APPRENTICE: FakeBackend(APPRENTICE)}),
    )
    assert agent.domain == "coding"
    assert "code" in agent.capabilities
    result = agent.run(
        "fix the bug",
        mode=BOUNDED,
        edits=({"path": "a", "old": "x", "new": "y"},),
    )
    assert result == "ran:bounded"
    assert len(backend.calls) == 1
    assert backend.calls[0].repo == tmp_path


def test_chat_surface_uses_the_coding_prompt_and_skill_bundle() -> None:
    from agency.forge.agent_skills import MAX_SKILL_CHARS, skill_for

    agent = CodingAgent()
    prompt = agent.system_prompt()
    assert CODING_SYSTEM_PROMPT in prompt
    assert "never merge" in prompt.lower()
    assert "SKILL: coding" in prompt
    assert 0 < len(skill_for("coding")) <= MAX_SKILL_CHARS


def test_coding_domain_is_registered_with_its_prompt() -> None:
    assert "coding" in DEFAULT_AGENT_DOMAINS
    prompt = (
        Path(__file__).parents[1]
        / "src/agency/factory/prompts_builtin/default_agents/default-agent-coding.md"
    )
    assert prompt.is_file()
    assert "Coding Agent" in prompt.read_text(encoding="utf-8")


def test_coding_domain_is_reachable_from_chat_routing() -> None:
    from agency.butler.router import DOMAIN_KEYWORDS
    from agency.orchestrator import TOOL_CAPABLE_DOMAINS

    assert "coding" in DOMAIN_KEYWORDS
    assert "refactor" in DOMAIN_KEYWORDS["coding"]
    assert "coding" in TOOL_CAPABLE_DOMAINS


def test_dynamic_skills_load_only_published_metadata(tmp_path) -> None:
    from agency.agents.skill_bundle import dynamic_skill_prompt, render_dynamic_skills
    from agency.skills.registry import SkillSpec, SkillStatus

    class FakeRegistry:
        def __init__(self) -> None:
            self.data = {
                ("skill.a", "1.0.0"): SkillSpec(
                    skill_id="skill.a",
                    version="1.0.0",
                    name="A skill",
                    description="Do the safe thing",
                    implementation="documentation-only",
                    status=SkillStatus.PUBLISHED,
                ),
                ("skill.b", "1.0.0"): SkillSpec(
                    skill_id="skill.b",
                    version="1.0.0",
                    name="Draft skill",
                    description="Not ready",
                    status=SkillStatus.DRAFT,
                ),
            }

        def get(self, skill_id: str, version: str) -> SkillSpec:
            return self.data[(skill_id, version)]

    registry = FakeRegistry()
    text = dynamic_skill_prompt(
        [("skill.a", "1.0.0"), ("skill.b", "1.0.0"), ("missing", "1.0.0")],
        registry=registry,
    )
    assert "skill.a@1.0.0" in text
    assert "skill.b" not in text
    assert "missing" not in text
    assert "metadata only" in text
    assert render_dynamic_skills(()) == ""


def test_coding_agent_appends_dynamic_skills_when_given_refs() -> None:
    from agency.skills.registry import SkillSpec, SkillStatus

    class OneSkill:
        def get(self, skill_id: str, version: str) -> SkillSpec:
            return SkillSpec(
                skill_id=skill_id,
                version=version,
                name="Review skill",
                description="Review before merge",
                status=SkillStatus.PUBLISHED,
            )

    agent = CodingAgent(skill_refs=(("review.skill", "1.0.0"),), skill_registry=OneSkill())
    prompt = agent.system_prompt()
    assert "SKILL: coding" in prompt
    assert "review.skill@1.0.0" in prompt


def test_progressive_disclosure_ranks_relevant_skills(tmp_path) -> None:
    import asyncio

    from agency.agents.skill_bundle import dynamic_skill_prompt
    from agency.skills.registry import SkillSpec, SkillStatus

    class Registry:
        def __init__(self) -> None:
            self.data = {
                "payment.refund": SkillSpec(
                    skill_id="payment.refund",
                    version="1.0.0",
                    name="Refund handling",
                    description="Refund payment charges safely",
                    status=SkillStatus.PUBLISHED,
                ),
                "docs.write": SkillSpec(
                    skill_id="docs.write",
                    version="1.0.0",
                    name="Documentation",
                    description="Write user documentation",
                    status=SkillStatus.PUBLISHED,
                ),
                "api.smoke": SkillSpec(
                    skill_id="api.smoke",
                    version="1.0.0",
                    name="Smoke test",
                    description="Smoke test a running API",
                    status=SkillStatus.PUBLISHED,
                ),
            }

        def get(self, skill_id: str, version: str) -> SkillSpec:
            return self.data[skill_id]

    registry = Registry()
    refs = tuple((key, "1.0.0") for key in registry.data)
    text = dynamic_skill_prompt(refs, registry=registry, task="fix refund payment bug")
    assert "RELEVANT SKILLS" in text
    assert "payment.refund@1.0.0" in text
    assert "Refund payment charges safely" in text
    assert "docs.write" not in text
    assert "api.smoke" not in text

    assert dynamic_skill_prompt(refs, registry=registry, task="zzz unrelated qqq") == ""

    agent = CodingAgent(skill_refs=refs, skill_registry=registry)
    prompt = asyncio.run(agent.handle("fix refund payment bug"))
    assert "RELEVANT SKILLS" in prompt
    assert "payment.refund" in prompt


def test_coding_agent_reads_skill_refs_from_a_blueprint() -> None:
    class Blueprint:
        skill_refs = (("review.skill", "1.0.0"),)

    class Registry:
        def get(self, skill_id: str, version: str):
            from agency.skills.registry import SkillSpec, SkillStatus

            return SkillSpec(
                skill_id=skill_id,
                version=version,
                name="Blueprint skill",
                description="Attached by the blueprint",
                status=SkillStatus.PUBLISHED,
            )

    agent = CodingAgent.from_blueprint(Blueprint(), skill_registry=Registry())
    assert agent.skill_refs == (("review.skill", "1.0.0"),)
    assert "Blueprint skill" in agent.system_prompt()


def test_work_order_keeps_the_worker_role_distinct_from_the_coding_domain() -> None:
    from agency.forge.work_order import WorkOrder, render_work_order

    with pytest.raises(ValueError, match="unknown forge role"):
        WorkOrder(title="Fix bug", task="fix it", repo=str(Path.cwd()), role="coding")
    order = WorkOrder(title="Fix bug", task="fix it", repo=str(Path.cwd()), role="striker")
    assert "SKILL: striker" in render_work_order(order)


def test_router_source_has_no_process_execution() -> None:
    source = (Path(router_mod.__file__)).read_text(encoding="utf-8")
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source
