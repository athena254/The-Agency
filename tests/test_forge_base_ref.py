"""Tests for the optional Forge base_ref (IDE branch handoff)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.forge.evidence import EvidenceStore
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps
from agency.prototype.forge_api import ForgeGateway, ForgeJobRequest
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report


def test_default_base_ref_survives_wire_round_trip() -> None:
    request = ForgeJobRequest(request_id="default-ref", title="Review", task="Review this patch")
    assert ForgeJobRequest.model_validate_json(request.model_dump_json()) == request


def test_forge_job_request_validates_base_ref() -> None:
    payload = ForgeJobRequest(
        request_id="ide-handoff",
        title="Review IDE branch",
        task="Review changes from IDE session",
        base_ref="ide/ide_abc123",
    )
    assert payload.base_ref == "ide/ide_abc123"
    with pytest.raises(ValidationError):
        ForgeJobRequest.model_validate(
            {
                "request_id": "ide-handoff",
                "title": "Review IDE branch",
                "task": "Review changes from IDE session",
                "base_ref": "../outside/repo",
            }
        )


def test_gateway_submit_records_base_ref(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="ide-handoff",
            title="Review IDE branch",
            task="Review changes from IDE session",
            base_ref="ide/ide_abc123",
        )
        job, replayed = gateway.submit(
            request_id="ide-handoff", fingerprint="fp-ide", payload=payload, scope="docs"
        )
        assert replayed is False
        assert job["base_ref"] == "ide/ide_abc123"
        assert gateway.raw_job(job["job_id"]).base_ref == "ide/ide_abc123"
    finally:
        gateway.close()


def test_dispatch_passes_base_ref_to_runner(tmp_path: Path) -> None:
    seen: list[str] = []

    def runner(*_args: object, **kwargs: object) -> object:
        seen.append(str(kwargs.get("base_ref", "")))
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
    )
    try:
        ops.submit_once(
            request_key="ide-handoff",
            fingerprint="fp-ide",
            title="Review IDE branch",
            task="Review changes from IDE session",
            repo=FAKE_REPO,
            scope="docs",
            base_ref="ide/ide_abc123",
        )
        job = ops.dispatch_next()
        assert job is not None
        assert seen == ["ide/ide_abc123"]
    finally:
        ops.close()
