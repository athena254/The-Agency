"""Exercise memory through issued agents and the real orchestrator with scripted model choices."""

import json
import random

from agency.factory.default_agents import DEFAULT_AGENT_DOMAINS
from agency.orchestrator import AgencyOrchestrator, service_tool_config


class MemoryScript:
    def __init__(self):
        self.actions = []
        self.prompts = []

    async def generate(self, prompt, context=None):
        self.prompts.append(prompt)
        if self.actions:
            return json.dumps({"action": self.actions.pop(0)})
        return json.dumps({"final": "Memory experiment completed"})


async def test_agent_memory_corrections(tmp_path, monkeypatch):
    from agency.api.server import _seed_governed_defaults

    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "test-governor")
    model = MemoryScript()
    orch = AgencyOrchestrator(
        llm=model,
        config=service_tool_config(),
        memory_db_path=str(tmp_path / "memory.db"),
        skill_db_path=str(tmp_path / "skills.db"),
    )
    await orch.start()
    try:
        issued = _seed_governed_defaults(orch._identity_registry, orch._runtime_registry)
        domains = random.Random(20261221).sample(list(DEFAULT_AGENT_DOMAINS), 4)
        for i, domain in enumerate(domains):
            agent = issued[domain]
            marker = ["amberlark", "cobaltsparrow", "silverfinch", "jadeheron"][i]
            old = f"{marker} delivery day is Tuesday"
            new = f"{marker} delivery day is Friday"

            async def run_step(name, args, agent_id=agent.id):
                model.prompts.clear()
                model.actions = [{"name": name, "args": args}]
                task = await orch.submit_task(
                    "Memory check",
                    "Use the memory tool once and report success.",
                    agent_id=agent_id,
                )
                result = await orch.execute_task(task.task_id)
                assert result.status.value == "completed"
                assert len(model.prompts) >= 2 and f"Tool '{name}' succeeded" in model.prompts[-1]
                return model.prompts[-1].rsplit(f"Tool '{name}' succeeded", 1)[1]

            await run_step("memory_write", {"content": old})
            assert old in await run_step("memory_query", {"query": marker})
            await run_step("memory_write", {"content": new})
            answer = await run_step("memory_query", {"query": marker})
            assert new in answer
            other = issued[domains[(i + 1) % len(domains)]]
            foreign = await run_step("memory_query", {"query": marker}, other.id)
            assert old not in foreign and new not in foreign
            print(
                "PROBE",
                domain,
                "original_still_visible",
                old in answer,
                "correction_visible",
                new in answer,
                "isolated",
                True,
            )
    finally:
        await orch.stop()
