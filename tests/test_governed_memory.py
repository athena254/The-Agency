"""ADR-005 governed locked-memory tests (hermetic, no live services)."""

from __future__ import annotations

import inspect
import time

import pytest

from agency.memory.governed import (
    DEFAULT_FIELDS,
    DecisionBoundMemoryScope,
    FieldLevel,
    GovernedMemoryDenied,
    GovernedMemoryGrant,
)
from agency.memory.service.types import MemoryItem, MemoryTier
from agency.memory.service.scope import PrincipalMemoryScope, PrincipalScope
from agency.memory.service.item_store import MemoryStore
from agency.tools.base import ToolContext
from agency.tools.builtin.memory import MemoryQueryTool, MemoryWriteTool


def _principal(owner_id: str) -> PrincipalScope:
    return PrincipalScope(owner_id=owner_id, transport="local", subject_id="subject")


def _levels(**overrides: FieldLevel) -> dict[str, FieldLevel]:
    policy = {name: FieldLevel.READ for name in DEFAULT_FIELDS}
    policy.update(overrides)
    return policy


def _grant(**overrides: object) -> GovernedMemoryGrant:
    defaults: dict[str, object] = {
        "decision_id": "dec_governed_1",
        "owner": _principal("owner"),
        "field_levels": _levels(),
        "ttl_seconds": 3600,
        "expires_at": time.time() + 3600,
    }
    defaults.update(overrides)
    return GovernedMemoryGrant(**defaults)  # type: ignore[arg-type]


def test_field_levels_and_default_taxonomy() -> None:
    assert [level.value for level in FieldLevel] == ["none", "metadata", "read", "write"]
    assert DEFAULT_FIELDS == ("content", "title", "tags", "tier", "created_at")


def test_grant_validates_all_fields_exactly() -> None:
    base: dict[str, object] = {
        "decision_id": "dec_1",
        "owner": _principal("owner"),
        "field_levels": _levels(),
        "ttl_seconds": 60,
        "expires_at": time.time() + 60,
    }

    class FakeOwner(PrincipalScope):
        pass

    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "decision_id": ""})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "decision_id": 123})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "owner": object()})
    with pytest.raises(ValueError):
        GovernedMemoryGrant(
            **{
                **base,
                "owner": FakeOwner(owner_id="x", transport="local", subject_id="s"),
            }
        )
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "field_levels": {"bogus": FieldLevel.READ}})
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "field_levels": {"content": "read"}})
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "ttl_seconds": 0})
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "expires_at": float("nan")})
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "consumers": [_principal("c")]})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        GovernedMemoryGrant(**{**base, "denials": ("not-a-principal",)})  # type: ignore[arg-type]


async def test_scope_rejects_wrong_types_and_takes_no_caller_agent_id(
    test_memory_store: MemoryStore,
) -> None:
    grant = _grant()
    with pytest.raises(TypeError):
        DecisionBoundMemoryScope(object(), grant)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DecisionBoundMemoryScope(test_memory_store, object())  # type: ignore[arg-type]

    class FakeGrant(GovernedMemoryGrant):
        pass

    fake = FakeGrant(
        decision_id="dec_fake",
        owner=_principal("owner"),
        field_levels=_levels(),
        ttl_seconds=60,
        expires_at=time.time() + 60,
    )
    with pytest.raises(TypeError):
        DecisionBoundMemoryScope(test_memory_store, fake)

    scope = DecisionBoundMemoryScope(test_memory_store, grant)
    assert scope.agent_id == grant.owner.agent_id
    assert scope.agent_id.startswith("principal:")
    assert "agent_id" not in inspect.signature(scope.query).parameters
    assert "agent_id" not in inspect.signature(scope.list_memories).parameters
    assert "agent_id" not in inspect.signature(scope.write).parameters


async def test_projection_hides_none_and_marks_metadata_only(
    test_memory_store: MemoryStore,
) -> None:
    grant = _grant(
        field_levels=_levels(
            title=FieldLevel.METADATA,
            tags=FieldLevel.NONE,
            tier=FieldLevel.READ,
            created_at=FieldLevel.NONE,
        )
    )
    scope = DecisionBoundMemoryScope(test_memory_store, grant)
    item = await test_memory_store.store(
        MemoryItem(
            agent_id=scope.agent_id,
            content="Alpha Title\nsecret body alpha",
            tags=["tag-secret"],
            tier=MemoryTier.HOT,
        )
    )
    view = scope.project(item)
    assert set(view) == {"content", "title", "tier"}
    assert view["content"] == "Alpha Title\nsecret body alpha"
    assert view["title"] == "<metadata:title>"
    assert view["tier"] == "hot"
    assert "tag-secret" not in str(view)

    closed = DecisionBoundMemoryScope(
        test_memory_store,
        _grant(field_levels={name: FieldLevel.NONE for name in DEFAULT_FIELDS}),
    )
    assert closed.project(item) == {}


async def test_scope_is_sql_bound_with_no_unscoped_fallback(
    test_memory_store: MemoryStore,
) -> None:
    scope = DecisionBoundMemoryScope(test_memory_store, _grant())
    await test_memory_store.store(MemoryItem(agent_id=scope.agent_id, content="owner needle alpha"))
    await test_memory_store.store(MemoryItem(agent_id="other-agent", content="other needle beta"))

    listed = await scope.list_memories()
    assert [view["content"] for view in listed] == ["owner needle alpha"]
    assert [view["content"] for view in await scope.query("needle")] == ["owner needle alpha"]
    assert await scope.query("beta") == []
    assert scope.agent_id != "other-agent"


async def test_expired_grant_denies(test_memory_store: MemoryStore) -> None:
    expired = _grant(expires_at=time.time() - 1)
    assert expired.is_expired()
    with pytest.raises(GovernedMemoryDenied):
        expired.check()
    with pytest.raises(GovernedMemoryDenied):
        DecisionBoundMemoryScope(test_memory_store, expired)

    live = _grant()
    assert not live.is_expired()
    with pytest.raises(GovernedMemoryDenied):
        live.check(now=live.expires_at + 1)


async def test_owner_or_consumer_deny_blocks_grant(test_memory_store: MemoryStore) -> None:
    owner = _principal("owner")
    consumer = _principal("consumer")
    stranger = _principal("stranger")
    base: dict[str, object] = {
        "decision_id": "dec_deny",
        "owner": owner,
        "field_levels": _levels(),
        "ttl_seconds": 60,
        "expires_at": time.time() + 60,
        "consumers": (consumer,),
    }
    assert not GovernedMemoryGrant(**base).is_blocked()  # type: ignore[arg-type]
    with pytest.raises(GovernedMemoryDenied):
        GovernedMemoryGrant(**{**base, "denials": (owner,)}).check()  # type: ignore[arg-type]
    with pytest.raises(GovernedMemoryDenied):
        GovernedMemoryGrant(**{**base, "denials": (consumer,)}).check()  # type: ignore[arg-type]
    unrelated = GovernedMemoryGrant(**{**base, "denials": (stranger,)})  # type: ignore[arg-type]
    assert not unrelated.is_blocked()
    DecisionBoundMemoryScope(test_memory_store, unrelated)


async def test_audit_exposes_decision_and_levels_without_secrets(
    test_memory_store: MemoryStore,
) -> None:
    grant = _grant(field_levels=_levels(content=FieldLevel.READ, tags=FieldLevel.NONE))
    scope = DecisionBoundMemoryScope(test_memory_store, grant)
    await test_memory_store.store(
        MemoryItem(agent_id=scope.agent_id, content="AUDIT_SECRET_MARKER")
    )
    record = scope.audit_record()
    assert record["decision_id"] == "dec_governed_1"
    assert record["field_levels"]["content"] == "read"
    assert record["field_levels"]["tags"] == "none"
    assert set(record["field_levels"]) == set(DEFAULT_FIELDS)
    assert "AUDIT_SECRET_MARKER" not in str(record)


async def test_tools_accept_governed_scope_additively(
    test_memory_store: MemoryStore,
) -> None:
    scope = DecisionBoundMemoryScope(test_memory_store, _grant())
    await test_memory_store.store(
        MemoryItem(agent_id=scope.agent_id, content="governed canary token")
    )
    ctx = ToolContext(agent_id="worker", task_id="task-1", memory_scope=scope)  # type: ignore[arg-type]
    result = await MemoryQueryTool(scoped=True).run({"query": "governed"}, ctx)
    assert result.ok is True
    assert result.output[0]["content"] == "governed canary token"
    assert result.evidence["decision_id"] == "dec_governed_1"
    assert result.evidence["field_levels"]["content"] == "read"
    assert result.evidence["governed"] is True
    assert result.evidence["result_count"] == 1

    bad = await MemoryQueryTool(scoped=True).run(
        {"query": "governed", "agent_id": "other-agent"}, ctx
    )
    assert bad.ok is False
    assert "agent_id" in (bad.error or "")

    legacy = PrincipalMemoryScope(test_memory_store, _principal("legacy"))
    await test_memory_store.store(
        MemoryItem(agent_id=legacy.agent_id, content="legacy canary token")
    )
    legacy_ctx = ToolContext(agent_id="worker", task_id="task-1", memory_scope=legacy)
    legacy_result = await MemoryQueryTool(scoped=True).run({"query": "legacy"}, legacy_ctx)
    assert legacy_result.ok is True
    assert legacy_result.output[0]["content"] == "legacy canary token"
    assert "governed" not in legacy_result.evidence


async def test_governed_write_respects_field_levels(
    test_memory_store: MemoryStore,
) -> None:
    read_only = DecisionBoundMemoryScope(test_memory_store, _grant(field_levels=_levels()))
    denied = await MemoryWriteTool(scoped=True).run(
        {"content": "no write allowed"},
        ToolContext(agent_id="worker", task_id="task-1", memory_scope=read_only),  # type: ignore[arg-type]
    )
    assert denied.ok is False
    assert "denied" in (denied.error or "").lower()

    writable = DecisionBoundMemoryScope(
        test_memory_store,
        _grant(
            decision_id="dec_write",
            field_levels={name: FieldLevel.WRITE for name in DEFAULT_FIELDS},
        ),
    )
    allowed = await MemoryWriteTool(scoped=True).run(
        {"content": "allowed body", "title": "Allowed"},
        ToolContext(agent_id="worker", task_id="task-1", memory_scope=writable),  # type: ignore[arg-type]
    )
    assert allowed.ok is True
    assert allowed.evidence["decision_id"] == "dec_write"
    item = await test_memory_store.get(allowed.output["id"])
    assert item is not None
    assert item.agent_id == writable.agent_id
    assert item.content == "Allowed\nallowed body"


def test_grant_from_passed_decision_is_decision_bound() -> None:
    from agency.lattice.governance import DecisionOutcome
    from agency.memory.governed import grant_from_decision

    owner = PrincipalScope(owner_id="o", transport="local", subject_id="s")
    outcome = DecisionOutcome("passed", True, 2, 0, 0, 2, (), (), "dec-1")
    grant = grant_from_decision(
        decision_id="dec-1",
        outcome=outcome,
        owner=owner,
        consumers=(),
        field_levels={"content": FieldLevel.READ},
        ttl_seconds=60,
        now=100.0,
    )
    assert grant.decision_id == "dec-1"
    assert grant.expires_at == 160.0
    assert grant.level("content") is FieldLevel.READ
    assert grant.level("title") is FieldLevel.NONE


def test_grant_from_denied_or_mismatched_decision_is_blocked() -> None:
    from agency.lattice.governance import DecisionOutcome
    from agency.memory.governed import grant_from_decision

    owner = PrincipalScope(owner_id="o", transport="local", subject_id="s")
    denied = DecisionOutcome("denied", False, 0, 1, 0, 1, (), ("veto",), "dec-2")
    with pytest.raises(GovernedMemoryDenied):
        grant_from_decision(
            decision_id="dec-2",
            outcome=denied,
            owner=owner,
            consumers=(),
            field_levels={"content": FieldLevel.READ},
            ttl_seconds=60,
        )
    passed = DecisionOutcome("passed", True, 1, 0, 0, 1, (), (), "dec-3")
    with pytest.raises(GovernedMemoryDenied):
        grant_from_decision(
            decision_id="dec-other",
            outcome=passed,
            owner=owner,
            consumers=(),
            field_levels={"content": FieldLevel.READ},
            ttl_seconds=60,
        )
