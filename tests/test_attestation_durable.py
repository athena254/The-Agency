"""Durable attestation and the prompt-publication gate (RED-first evidence)."""

from __future__ import annotations

import pytest

from agency.capability.adapters import PromptCapabilityAdapter
from agency.capability.attestation import (
    AttestationError,
    AttestationStore,
)
from agency.capability.contract import CapabilityRef, CapabilityType
from agency.factory.prompts import (
    PromptKind,
    PromptRegistry,
    PromptSpec,
    PromptStatus,
)
from agency.factory.requested_agent import RequestedAgentService

DIGEST = "sha256:" + "c" * 64
DIGEST2 = "sha256:" + "d" * 64


def _auth(approver: str, permission: str) -> bool:
    return approver == "lead" and permission == "capability.publish"


def _ref(cid: str, ctype: CapabilityType = CapabilityType.SKILL) -> CapabilityRef:
    return CapabilityRef(ctype, cid, "1.0.0")


def _prompt_spec(pid: str, status: PromptStatus = PromptStatus.DRAFT) -> PromptSpec:
    return PromptSpec(
        prompt_id=pid,
        version="1.0.0",
        name=pid,
        description="prompt for gate tests",
        domain="tests",
        kind=PromptKind.SEGMENT,
        body="Body for {{TARGET}}",
        provenance="test",
        status=status,
    )


def _register_prompt(reg: PromptRegistry, pid: str) -> None:
    reg.register(_prompt_spec(pid))


def _publish_prompt(reg: PromptRegistry, pid: str) -> None:
    reg.transition(pid, "1.0.0", PromptStatus.TESTING)
    reg.transition(pid, "1.0.0", PromptStatus.APPROVED, "tests passed")
    reg.publish(pid, "1.0.0", "human review")


def _prompt_digest(reg: PromptRegistry, pid: str) -> str:
    return PromptCapabilityAdapter(reg).get(pid, "1.0.0").content_digest


class _NoopFactory:  # pragma: no cover - only satisfies the constructor type at runtime
    kernel_registry = object()


def _service(prompts: PromptRegistry, store: AttestationStore | None) -> RequestedAgentService:
    return RequestedAgentService(
        factory=_NoopFactory(),  # type: ignore[arg-type]
        prompt_registry=prompts,
        skill_registry=object(),  # type: ignore[arg-type]
        attestation_store=store,
        approver="lead",
        auto_promote=False,
    )


# --- 1. Durable store -------------------------------------------------------


def test_durable_attestation_survives_store_reopen(tmp_path) -> None:
    db = str(tmp_path / "attestations.db")
    store = AttestationStore(_auth, db_path=db)
    try:
        expected = store.issue(_ref("a"), DIGEST, "lead", "dec-1", "ev-1", "2026-01-01")
    finally:
        store.close()

    reopened = AttestationStore(_auth, db_path=db)
    try:
        assert reopened.get(_ref("a"), DIGEST) == expected
        assert reopened.lookup(_ref("a"), DIGEST) == expected
        assert reopened.get(_ref("a"), DIGEST2) is None
        assert reopened.list_all() == (expected,)
    finally:
        reopened.close()


def test_durable_duplicate_rejected_after_reopen(tmp_path) -> None:
    db = str(tmp_path / "attestations.db")
    store = AttestationStore(_auth, db_path=db)
    store.issue(_ref("a"), DIGEST, "lead", "dec-1", "ev-1")
    store.close()

    reopened = AttestationStore(_auth, db_path=db)
    try:
        with pytest.raises(AttestationError, match="duplicate attestation"):
            reopened.issue(_ref("a"), DIGEST, "lead", "dec-2", "ev-2")
    finally:
        reopened.close()


def test_durable_store_keeps_authorization_gate(tmp_path) -> None:
    db = str(tmp_path / "attestations.db")
    store = AttestationStore(_auth, db_path=db)
    try:
        with pytest.raises(AttestationError, match="authorizer is required|not authorized"):
            AttestationStore(db_path=db).issue(_ref("a"), DIGEST, "bob", "d", "e")
        with pytest.raises(AttestationError, match="not authorized"):
            store.issue(_ref("a"), DIGEST, "bob", "d", "e")
        assert store.get(_ref("a"), DIGEST) is None
    finally:
        store.close()


# --- 2. publish_prompt gate -------------------------------------------------


def test_publish_prompt_fails_closed_without_store(tmp_path) -> None:
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    try:
        _register_prompt(prompts, "p1")
        service = _service(prompts, None)
        with pytest.raises(AttestationError, match="requires a configured attestation store"):
            service.publish_prompt("p1", "1.0.0", approver="lead", evidence="review")
        assert prompts.get("p1", "1.0.0").status is PromptStatus.DRAFT
    finally:
        prompts.close()


def test_publish_prompt_fails_closed_without_attestation(tmp_path) -> None:
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    store = AttestationStore(_auth, db_path=str(tmp_path / "attestations.db"))
    try:
        _register_prompt(prompts, "p1")
        service = _service(prompts, store)
        with pytest.raises(AttestationError, match="requires attestation"):
            service.publish_prompt("p1", "1.0.0", approver="lead", evidence="review")
        assert prompts.get("p1", "1.0.0").status is PromptStatus.DRAFT
    finally:
        prompts.close()
        store.close()


def test_publish_prompt_promotes_attested_prompt(tmp_path) -> None:
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    store = AttestationStore(_auth, db_path=str(tmp_path / "attestations.db"))
    try:
        _register_prompt(prompts, "p1")
        digest = _prompt_digest(prompts, "p1")
        store.issue(_ref("p1", CapabilityType.PROMPT), digest, "lead", "d-1", "e-1")

        service = _service(prompts, store)
        published = service.publish_prompt("p1", "1.0.0", approver="lead", evidence="review")
        assert published.status is PromptStatus.PUBLISHED

        contract = PromptCapabilityAdapter(prompts, store.lookup).get("p1", "1.0.0")
        assert contract.lifecycle_state == "PUBLISHED"
        assert prompts.is_published("p1", "1.0.0")
    finally:
        prompts.close()
        store.close()


def test_publish_prompt_cannot_bypass_registry_authorizer(tmp_path) -> None:
    prompts = PromptRegistry(
        str(tmp_path / "prompts.db"),
        publish_authorizer=lambda actor, perm: perm == "prompt.publish" and actor == "lead",
    )
    store = AttestationStore(_auth, db_path=str(tmp_path / "attestations.db"))
    try:
        _register_prompt(prompts, "p1")
        digest = _prompt_digest(prompts, "p1")
        store.issue(_ref("p1", CapabilityType.PROMPT), digest, "lead", "d-1", "e-1")
        service = _service(prompts, store)
        with pytest.raises(ValueError, match="publication denied by authorizer"):
            service.publish_prompt("p1", "1.0.0", approver="intruder", evidence="review")
        assert prompts.get("p1", "1.0.0").status is not PromptStatus.PUBLISHED
    finally:
        prompts.close()
        store.close()


# --- 3. Prompt adapter projection against a durable lookup -----------------


def test_prompt_projection_uses_durable_lookup(tmp_path) -> None:
    prompts = PromptRegistry(str(tmp_path / "prompts.db"))
    store = AttestationStore(_auth, db_path=str(tmp_path / "attestations.db"))
    try:
        _register_prompt(prompts, "p1")
        _publish_prompt(prompts, "p1")
        unattested = PromptCapabilityAdapter(prompts, store.lookup).get("p1", "1.0.0")
        assert unattested.lifecycle_state == "PUBLISHED_UNATTESTED"
        assert unattested.native_state == "PUBLISHED"

        digest = unattested.content_digest
        store.issue(_ref("p1", CapabilityType.PROMPT), digest, "lead", "d-1", "e-1")
        attested = PromptCapabilityAdapter(prompts, store.lookup).get("p1", "1.0.0")
        assert attested.lifecycle_state == "PUBLISHED"
        assert attested.native_state == "PUBLISHED"
    finally:
        prompts.close()
        store.close()
