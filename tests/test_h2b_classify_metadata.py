"""H-2b classify metadata: same-process reconcile must keep composed prompts.

``classify`` rebuilt the candidate identity from typed metadata only, so a
prompt-pinned legacy identity activated in this process lost its composed
``system_prompt``/``prompt_refs``/sha/params when classification reconciled
the live kernel identity. Classification must instead build the same
expected metadata as activate/recover/reversion, and — when no resolver is
available in this process — preserve the composed keys of the live kernel
identity it is replacing (fail closed only when there is no live identity
whose composed keys could be preserved).
"""

from __future__ import annotations

import pytest

from agency.factory.default_agents import DEFAULT_AGENT_OWNER, default_agent_prompt_refs
from agency.kernel.identity import IdentitySource, Role
from tests.test_factory_default_agents import _allow_governor_permissions, _default_factory

_COMPOSED_KEYS = ("system_prompt", "prompt_refs", "prompt_composed_sha256", "prompt_params")


def _legacy_prompt_pinned_active(tmp_path):
    factory, prompts = _default_factory(tmp_path, authorizer=_allow_governor_permissions)
    factory.create(
        "legacy-research",
        "1.0.0",
        "Legacy Research",
        domain="research",
        capabilities=["research", "respond"],
        prompt_refs=default_agent_prompt_refs("research"),
        creator="legacy-import",
    )
    assert factory.get("legacy-research", "1.0.0").role is Role.UNCLASSIFIED
    factory.approve("legacy-research", "1.0.0", approver="human-lead", evidence="legacy import")
    agent = factory.activate("legacy-research", "1.0.0")
    return factory, prompts, agent


def _classify(factory):
    return factory.classify(
        "legacy-research",
        "1.0.0",
        role=Role.DOMAIN,
        owner_id=DEFAULT_AGENT_OWNER,
        actor="human-lead",
        evidence="Legacy default research agent classified at startup reconciliation",
        identity_source=IdentitySource.FACTORY_BLUEPRINT,
    )


def test_same_process_classify_preserves_composed_fields_without_resolver(tmp_path) -> None:
    factory, prompts, agent = _legacy_prompt_pinned_active(tmp_path)
    try:
        composed_before = {
            key: agent.metadata[key] for key in _COMPOSED_KEYS if key in agent.metadata
        }
        assert composed_before["system_prompt"]
        assert composed_before["prompt_refs"]
        assert composed_before["prompt_composed_sha256"]

        # Same-process reconcile where the resolver is no longer wired: the
        # live kernel identity is the only source of the composed prompt.
        factory._prompt_resolver = None  # type: ignore[attr-defined]
        classified = _classify(factory)
        assert classified.role is Role.DOMAIN

        live = factory.kernel_registry.get(agent.id)
        assert live is not None
        assert live.id == agent.id
        assert live.role is Role.DOMAIN
        assert live.owner_id == DEFAULT_AGENT_OWNER
        for key, expected in composed_before.items():
            assert live.metadata[key] == expected
        runtime_record = factory.runtime_registry.get_agent(agent.id)
        assert runtime_record is not None and runtime_record.agent is live
    finally:
        factory.close()
        prompts.close()


def test_same_process_classify_recomposes_prompt_fields_with_resolver(tmp_path) -> None:
    factory, prompts, agent = _legacy_prompt_pinned_active(tmp_path)
    try:
        classified = _classify(factory)
        assert classified.role is Role.DOMAIN
        live = factory.kernel_registry.get(agent.id)
        assert live is not None and live.id == agent.id and live.role is Role.DOMAIN
        assert live.metadata["system_prompt"] == agent.metadata["system_prompt"]
        assert live.metadata["prompt_refs"] == agent.metadata["prompt_refs"]
        assert live.metadata["prompt_composed_sha256"] == agent.metadata["prompt_composed_sha256"]
    finally:
        factory.close()
        prompts.close()


def test_classify_prompt_pinned_without_resolver_or_live_identity_fails_closed(tmp_path) -> None:
    factory, prompts = _default_factory(tmp_path, authorizer=_allow_governor_permissions)
    try:
        factory.create(
            "legacy-draft",
            "1.0.0",
            "Legacy Draft",
            domain="research",
            capabilities=["research", "respond"],
            prompt_refs=default_agent_prompt_refs("research"),
            creator="legacy-import",
        )
        factory._prompt_resolver = None  # type: ignore[attr-defined]
        with pytest.raises(ValueError, match="prompt resolver"):
            factory.classify(
                "legacy-draft",
                "1.0.0",
                role=Role.DOMAIN,
                owner_id=DEFAULT_AGENT_OWNER,
                actor="human-lead",
                evidence="Legacy draft classified without a resolver",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
            )
        assert factory.get("legacy-draft", "1.0.0").role is Role.UNCLASSIFIED
    finally:
        factory.close()
        prompts.close()
