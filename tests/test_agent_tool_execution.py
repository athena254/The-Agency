"""Exercise real tool execution with issued identities and a scripted model."""

import json

import pytest

from agency.factory.default_agents import DEFAULT_AGENT_DOMAINS
from agency.orchestrator import AgencyOrchestrator, service_tool_config


class ScriptedModel:
    def __init__(self):
        self.prompts = []

    async def generate(self, prompt, context=None):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            return '{"action":{"name":"calculator","args":{"expression":"123*37"}}}'
        if len(self.prompts) == 2:
            return '{"action":{"name":"utc_time","args":{}}}'
        return '{"final":"verified with local tools"}'


@pytest.mark.parametrize("domain", DEFAULT_AGENT_DOMAINS)
async def test_default_agent_executes_local_tools_with_scoped_context(
    tmp_path, monkeypatch, domain
):
    from agency.api.server import _seed_governed_defaults

    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "test-governor")
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)
    llm = ScriptedModel()
    orch = AgencyOrchestrator(
        llm=llm,
        config=service_tool_config(),
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / "skills.db"),
    )
    await orch.start()
    try:
        issued = _seed_governed_defaults(orch._identity_registry, orch._runtime_registry)
        agent = issued[domain]
        task = await orch.submit_task("Compute", "Multiply and report UTC", agent_id=agent.id)
        result = await orch.execute_task(task.task_id)
        assert result.status.value == "completed"
        assert len(llm.prompts) == 3
        advertised = json.loads(llm.prompts[0].rsplit("AVAILABLE TOOLS:\n", 1)[1].splitlines()[0])
        names = {spec["name"] for spec in advertised}
        assert {
            "read_file",
            "write_file",
            "shell",
            "calculator",
            "utc_time",
            "memory_query",
            "memory_write",
            "web_search",
            "web_fetch",
            "agency_skill",
            "list_agents",
            "delegate_task",
        } <= names
        assert "4551" in llm.prompts[1]
        assert "Tool 'utc_time' succeeded" in llm.prompts[2]
        assert "+00:00" in llm.prompts[2]
        # Host code execution is a default capability; Forge reads are not.
        assert "sandbox_exec" in names
        assert "forge_read" not in names
        orch._identity_registry.revoke(agent.id)
        revoked = orch._tool_context(agent.id, "after-revoke")
        assert revoked.metadata["allowed_tools"] == frozenset()
    finally:
        await orch.stop()


def test_disabled_service_utilities_are_not_advertised(monkeypatch):

    monkeypatch.setenv("AGENCY_TOOLS_ENABLE_UTILITIES", "false")
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)
    orch = AgencyOrchestrator(config=service_tool_config(), memory_db_path=":memory:")
    orch._build_tool_layer()
    names = {spec.name for spec in orch._tool_registry.list_specs()}
    assert not names.intersection({"calculator", "utc_time", "forge_read"})


# --- A1: service parity, revocation and cache discipline ----------------------


class _Status:
    """Blueprint-status double with the ``.value`` attribute the code reads."""

    def __init__(self, value):
        self.value = value


class _StubBlueprint:
    """Minimal blueprint double for the allowlist branch matrix."""

    def __init__(self, runtime_agent_id, status="ACTIVE", tool_requirements=("forge_read",)):
        self.runtime_agent_id = runtime_agent_id
        self.status = _Status(status)
        self.tool_requirements = tuple(tool_requirements)


class _StubFactory:
    """Serving-factory double: returns one blueprint or raises it."""

    def __init__(self, blueprint):
        self.blueprint = blueprint

    def get(self, blueprint_id, version):
        if isinstance(self.blueprint, Exception):
            raise self.blueprint
        return self.blueprint


async def _seeded_orchestrator(tmp_path, monkeypatch, llm=None, label="a1"):
    from agency.api.server import _seed_governed_defaults

    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / f"{label}-factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / f"{label}-prompts.db"))
    monkeypatch.setenv("AGENCY_AGENT_REQUEST_APPROVER", "test-governor")
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)
    orch = AgencyOrchestrator(
        llm=llm,
        config=service_tool_config(),
        memory_db_path=":memory:",
        skill_db_path=str(tmp_path / f"{label}-skills.db"),
    )
    await orch.start()
    issued = _seed_governed_defaults(orch._identity_registry, orch._runtime_registry)
    return orch, issued


@pytest.mark.parametrize(
    ("value", "enabled"),
    [("1", True), ("on", True), ("0", False), ("off", False), ("maybe", False), ("", False)],
)
def test_service_tool_config_parses_flags_fail_closed(monkeypatch, value, enabled):
    monkeypatch.setenv("AGENCY_TOOLS_ENABLE_UTILITIES", value)
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)
    config = service_tool_config()
    assert config["tools_enable_utilities"] is enabled
    # External opt-in never turns on by itself.
    assert config["tools_enable_optin_external"] is False


def test_service_tool_config_defaults_utilities_on_external_off(monkeypatch):
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_UTILITIES", raising=False)
    monkeypatch.delenv("AGENCY_TOOLS_ENABLE_OPTIN_EXTERNAL", raising=False)
    assert service_tool_config() == {
        "tools_enable_utilities": True,
        "tools_enable_optin_external": False,
    }


@pytest.mark.asyncio
async def test_factory_identity_without_attached_factory_keeps_explicit_allowlist(
    tmp_path, monkeypatch
):
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch)
    try:
        allowed = orch._resolve_allowed_tools(issued["research"].id)
        assert allowed is not None
        assert {"calculator", "utc_time", "memory_query", "memory_write", "sandbox_exec"} <= allowed
        assert "forge_read" not in allowed
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_default_agent_can_run_code_in_the_host_sandbox(tmp_path, monkeypatch):
    """The sandbox is not merely advertised: a default agent really executes code with it."""
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, label="sandbox")
    agent = issued["research"]
    try:
        assert "sandbox_exec" in orch._resolve_allowed_tools(agent.id)
        ctx = orch._tool_context(agent.id, "sandbox-probe")
        result = await orch._tool_registry.call("sandbox_exec", {"code": "print(6*7)"}, ctx)
        assert result.ok, result.error
        assert result.output["stdout"].strip() == "42"
        assert result.output["exit_code"] == 0
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_blueprint_state_and_runtime_identity_gate_the_allowlist(tmp_path, monkeypatch):
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch)
    agent = issued["research"]
    try:
        orch.attach_tool_factory(_StubFactory(_StubBlueprint(agent.id, status="DRAFT")))
        assert orch._resolve_allowed_tools(agent.id) == frozenset()
        orch.attach_tool_factory(_StubFactory(_StubBlueprint("some-other-agent")))
        assert orch._resolve_allowed_tools(agent.id) == frozenset()
        orch.attach_tool_factory(
            _StubFactory(
                _StubBlueprint(agent.id, status="ACTIVE", tool_requirements=("web_search",))
            )
        )
        assert "web_search" in orch._resolve_allowed_tools(agent.id)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_registry_failure_never_grants_tools(tmp_path, monkeypatch):
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch)
    agent = issued["research"]
    original = orch._identity_registry
    try:

        class _RaisingRegistry:
            def get(self, agent_id):
                raise RuntimeError("registry down")

        orch._identity_registry = _RaisingRegistry()
        assert orch._resolve_allowed_tools(agent.id) == frozenset()
    finally:
        orch._identity_registry = original
        await orch.stop()


@pytest.mark.asyncio
async def test_populated_cache_cannot_revive_a_revoked_identity(tmp_path, monkeypatch):
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch)
    revoked_agent = issued["research"]
    blueprint_agent = issued["work"]
    try:
        first = orch._resolve_allowed_tools(revoked_agent.id)
        assert first and orch._tool_allowlist_cache.get(revoked_agent.id) == first
        orch._identity_registry.revoke(revoked_agent.id)
        assert orch._resolve_allowed_tools(revoked_agent.id) == frozenset()
        post = orch._tool_context(revoked_agent.id, "post-revoke")
        assert post.metadata["allowed_tools"] == frozenset()

        # Same discipline when the blueprint stops being ACTIVE after caching.
        factory = _StubFactory(_StubBlueprint(blueprint_agent.id, status="ACTIVE"))
        orch.attach_tool_factory(factory)
        assert "forge_read" in orch._resolve_allowed_tools(blueprint_agent.id)
        factory.blueprint.status = _Status("REVOKED")
        assert orch._resolve_allowed_tools(blueprint_agent.id) == frozenset()
    finally:
        await orch.stop()


class _SequenceModel:
    """Scripted model: returns the queued actions in order, then a final answer."""

    def __init__(self, actions):
        self.actions = list(actions)
        self.prompts = []

    async def generate(self, prompt, context=None):
        self.prompts.append(prompt)
        if self.actions:
            return self.actions.pop(0)
        return '{"final":"done"}'


@pytest.mark.asyncio
async def test_revocation_mid_task_denies_subsequent_tool_calls(tmp_path, monkeypatch):
    from agency.kernel.audit import AuditFilter

    model = _SequenceModel(
        [
            '{"action":{"name":"calculator","args":{"expression":"6*7"}}}',
            '{"action":{"name":"utc_time","args":{}}}',
        ]
    )
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, llm=model)
    agent = issued["research"]
    original_generate = model.generate

    async def generate(prompt, context=None):
        result = await original_generate(prompt, context)
        # Revoke between the two tool calls of one in-flight task.
        if len(model.prompts) == 2:
            orch._identity_registry.revoke(agent.id)
        return result

    model.generate = generate
    try:
        task = await orch.submit_task("Revocation", "two tool calls", agent_id=agent.id)
        await orch.execute_task(task.task_id)
        # The first call ran before the revoke; the allowlist is re-resolved
        # for the second call, so it is denied and never executed.
        assert "Tool 'calculator' succeeded" in model.prompts[1]
        assert "Tool 'utc_time' succeeded" not in model.prompts[-1]
        assert "Tool 'utc_time' failed" in model.prompts[-1]
        assert "tool not provisioned for this agent" in model.prompts[-1]
        after = orch._tool_context(agent.id, "after")
        assert after.metadata["allowed_tools"] == frozenset()
        # Audit attribution: one executed call and one denied call, both
        # stamped with the agent that ran the task.
        calls = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.call"))
        assert [entry.target for entry in calls] == ["calculator"]
        errors = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.error"))
        assert [entry.target for entry in errors] == ["utc_time"]

        # The revoked identity is never selected again: _resolve_execution_agent
        # skips it and a fallback agent runs the task under its own identity,
        # so the revoked agent gains no further audit rows.
        model.actions = ['{"action":{"name":"utc_time","args":{}}}']
        second = await orch.submit_task("After", "post-revoke", agent_id=agent.id)
        executor = orch._resolve_execution_agent(second)
        assert executor is not None and executor != agent.id
        await orch.execute_task(second.task_id)
        calls_after = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.call"))
        errors_after = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.error"))
        assert len(calls_after) == len(calls)
        assert len(errors_after) == len(errors)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_caller_context_cannot_widen_the_tool_allowlist(tmp_path, monkeypatch):
    model = _SequenceModel([])
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, llm=model)
    try:
        task = await orch.submit_task(
            "Compute",
            "smuggle attempt",
            agent_id=issued["research"].id,
            context={"allowed_tools": ["forge_read", "sandbox_exec"], "tools": ["forge_read"]},
        )
        await orch.execute_task(task.task_id)
        advertised = json.loads(model.prompts[0].rsplit("AVAILABLE TOOLS:\n", 1)[1].splitlines()[0])
        names = {spec["name"] for spec in advertised}
        # Caller-named tools add nothing: nothing outside the agent's own allowlist is advertised.
        assert "forge_read" not in names
        assert not names - set(orch._resolve_allowed_tools(issued["research"].id))
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_borrowed_factory_lifetime_across_restart(tmp_path, monkeypatch):
    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch)
    agent = issued["research"]
    try:
        factory = _StubFactory(_StubBlueprint(agent.id, tool_requirements=("web_search",)))
        orch.attach_tool_factory(factory)
        assert "web_search" in orch._resolve_allowed_tools(agent.id)
        await orch.stop()
        await orch.start()
        # The borrow is process-scoped and survives an orchestrator restart.
        assert "web_search" in orch._resolve_allowed_tools(agent.id)
        # A factory closed underneath the borrow degrades to the explicit
        # default profile - it never reopens the legacy path.
        orch.attach_tool_factory(_StubFactory(RuntimeError("factory closed")))
        degraded = orch._resolve_allowed_tools(agent.id)
        assert degraded is not None
        assert {"calculator", "utc_time"} <= degraded
        assert "forge_read" not in degraded
    finally:
        await orch.stop()


# --- A2: executable matrix rows (identity source -> tool -> evidence) ---------


@pytest.mark.asyncio
async def test_matrix_denials_carry_audit_evidence(tmp_path, monkeypatch):
    """Unknown, malformed and non-provisioned calls all deny with audit rows."""
    from agency.kernel.audit import AuditFilter

    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, label="a2")
    agent = issued["research"]
    try:
        ctx = orch._tool_context(agent.id, "matrix")
        registry = orch._tool_registry
        unknown = await registry.call("definitely_not_a_tool", {}, ctx)
        assert not unknown.ok and "unknown tool" in unknown.error
        malformed = await registry.call("calculator", {"expression": 123}, ctx)
        assert not malformed.ok and "invalid args" in malformed.error
        sandbox = await registry.call("sandbox_exec", {"command": "echo hi"}, ctx)
        assert not sandbox.ok and "invalid args" in sandbox.error
        # A registered tool outside the agent's allowlist is denied as not provisioned.
        narrow = orch._tool_context(
            agent.id, "matrix-narrow", allowed_tools=frozenset({"calculator"})
        )
        utc = await registry.call("utc_time", {}, narrow)
        assert not utc.ok and "not provisioned" in utc.error
        ok = await registry.call("calculator", {"expression": "2+2"}, ctx)
        assert ok.ok
        denials = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.error"))
        targets = {entry.target for entry in denials}
        assert {"definitely_not_a_tool", "calculator", "sandbox_exec", "utc_time"} <= targets
        allowed_calls = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.call"))
        assert [entry.target for entry in allowed_calls] == ["calculator"]
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_beta_principal_restricts_tools_to_the_safe_pair(tmp_path, monkeypatch):
    """A beta principal on the legacy registry reaches only calculator/utc_time."""
    from agency.kernel.audit import AuditFilter
    from agency.tools.base import BetaPrincipal

    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, label="a2")
    agent = issued["research"]
    try:
        principal = BetaPrincipal(telegram_user_id=42, private_chat=True)
        ctx = orch._tool_context(agent.id, "beta", beta_principal=principal)
        registry = orch._tool_registry
        assert (await registry.call("utc_time", {}, ctx)).ok
        denied = await registry.call("memory_write", {"content": "x"}, ctx)
        assert not denied.ok and "beta" in (denied.error or "")
        denials = await orch._audit_log.query(AuditFilter(agent=agent.id, action="tool.error"))
        assert any(entry.target == "memory_write" for entry in denials)
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_default_blueprints_require_only_installed_tools(tmp_path, monkeypatch):
    """Specialist capabilities: every required tool is installed and allowed."""
    from agency.factory.default_agents import (
        DEFAULT_AGENT_DOMAINS,
        default_agent_blueprint_id,
    )
    from agency.factory.service import AgentFactory

    orch, issued = await _seeded_orchestrator(tmp_path, monkeypatch, label="a2")
    try:
        installed = {spec.name for spec in orch._tool_registry.list_specs()}
        factory = AgentFactory(
            str(tmp_path / "a2-factory.db"), authorizer=lambda _actor, _permission: True
        )
        try:
            for domain in DEFAULT_AGENT_DOMAINS:
                blueprint = factory.get(default_agent_blueprint_id(domain), "1.0.0")
                missing = set(blueprint.tool_requirements) - installed
                assert not missing, (domain, missing)
                allowed = orch._resolve_allowed_tools(issued[domain].id)
                assert set(blueprint.tool_requirements) <= allowed, domain
        finally:
            factory.close()
    finally:
        await orch.stop()
