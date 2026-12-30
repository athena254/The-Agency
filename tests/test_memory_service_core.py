"""Hermetic Stage 1-3 evidence for the Agency Memory Service (AMS).

No network, no secrets, no repository state: every test uses its own SQLite
file and Markdown root under pytest's tmp_path.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

import agency.memory.service.markdown as md
from agency.memory.service import MemoryConflictError, MemoryPrincipal, MemoryService
from agency.memory.service.models import MemoryDeniedError, MemoryValidationError

WS = "ws-alpha"
PROJECT = "proj-a"
SECRET_TEXT = "The private pilot decision must never appear in a denied response."


@pytest.fixture
async def service(tmp_path: Path) -> Any:
    svc = MemoryService(str(tmp_path / "memory.db"), tmp_path / "md")
    await svc.initialize()
    try:
        yield svc
    finally:
        await svc.close()


def principal(
    *,
    principal_id: str = "alice",
    workspace_id: str = WS,
    thread_id: str | None = "thread-1",
    project_id: str | None = PROJECT,
    roles: frozenset[str] = frozenset({"member"}),
) -> MemoryPrincipal:
    return MemoryPrincipal(
        principal_id,
        "human",
        workspace_id,
        thread_id=thread_id,
        project_id=project_id,
        roles=roles,
    )


async def add_active(
    svc: MemoryService,
    p: MemoryPrincipal,
    token: str,
    title: str,
    body: str,
    *,
    kind: str = "decision",
    target: str = "project",
) -> str:
    proposed = await svc.propose(
        p, f"propose-{token}", kind, title, body, [{"kind": "message", "id": "msg_842"}], target
    )
    await svc.approve(p, proposed["record_id"], f"approve-{token}", 1)
    return proposed["record_id"]


def forge_record(*, job_id: str = "job_forge_42", candidate: str = "a" * 40) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "status": "passed",
        "lease_status": "active",
        "base_sha": "b" * 40,
        "candidate_sha": candidate,
        "candidate_tree": "c" * 40,
        "report_digest": "d" * 64,
        "contract_digest": "e" * 64,
        "evidence_ref": "ev-123",
    }


async def test_exact_ticket_ids_rank_first(service: MemoryService) -> None:
    p = principal()
    bridge = await add_active(
        service, p, "bridge", "Bridge decision", "BRIDGE-314 was approved for the bridge."
    )
    ag = await add_active(
        service, p, "ag", "Agent decision", "AG-9413 records the agent storage rule."
    )

    bridge_hits = await service.search(p, "BRIDGE-314")
    ag_hits = await service.search(p, "where is AG-9413?")
    assert bridge_hits["items"][0]["record_id"] == bridge
    assert ag_hits["items"][0]["record_id"] == ag
    assert "BRIDGE-314" in bridge_hits["items"][0]["snippet"]
    assert "AG-9413" in ag_hits["items"][0]["snippet"]
    assert bridge_hits["retrieval_status"] == "ok"


@pytest.mark.parametrize(
    ("marker", "near_matches"),
    [
        (
            "BULK-run-01",
            [f"BULK-run-{index:02d} shares the bulk run marker" for index in range(2, 7)],
        ),
        ("SINGLEMARKER", [f"SINGLEMARKER appears in similar record {index}" for index in range(5)]),
    ],
)
async def test_exact_marker_outranks_shared_token_matches(
    service: MemoryService, marker: str, near_matches: list[str]
) -> None:
    p = principal()
    exact = await add_active(service, p, "exact-marker", "Exact marker", marker)
    for index, body in enumerate(near_matches):
        await add_active(service, p, f"near-{index}", "Similar marker", body)

    hits = await service.search(p, marker)

    assert hits["items"][0]["record_id"] == exact


async def test_old_decision_recalled_from_another_thread_same_project(
    service: MemoryService,
) -> None:
    p = principal()
    await add_active(
        service,
        p,
        "old",
        "Artifact storage decision",
        "Use the existing object store for the pilot; retention is covered in the linked discussion.",
    )
    other_thread = principal(thread_id="thread-2")
    hits = await service.search(
        other_thread, "Why did we keep the pilot object store and retention?"
    )
    assert len(hits["items"]) == 1
    assert hits["items"][0]["title"] == "Artifact storage decision"
    assert hits["items"][0]["source_refs"] == [{"kind": "message", "id": "msg_842"}]
    wrong_project = await service.search(
        principal(thread_id="thread-2", project_id="proj-b"), "object store"
    )
    assert wrong_project["items"] == []


async def test_project_decision_and_verified_forge_checkpoint(service: MemoryService) -> None:
    p = principal()
    decision = await add_active(
        service, p, "pd", "Project A decision", "Project A keeps the object store."
    )
    verified = await service.checkpoint(p, "job_forge_42", forge_record())
    assert verified["available"] is True
    assert verified["candidate_sha"] == "a" * 40 and verified["report_digest"] == "d" * 64

    hits = await service.search(p, "job_forge_42")
    record_ids = [item["record_id"] for item in hits["items"]]
    assert decision in {
        i["record_id"] for i in (await service.search(p, "Project A decision"))["items"]
    }
    assert verified["record_id"] in record_ids
    assert any(item["kind"] == "checkpoint" for item in hits["items"])

    for job_id, record, reason in (
        (
            "job_missing_sha",
            {
                k: v
                for k, v in forge_record(job_id="job_missing_sha").items()
                if k != "candidate_sha"
            },
            "candidate_sha_unverified",
        ),
        ("job_stale", {**forge_record(job_id="job_stale"), "lease_status": "stale"}, "stale_lease"),
        (
            "job_bad_digest",
            {**forge_record(job_id="job_bad_digest"), "report_digest": "a" * 40},
            "report_digest_unverified",
        ),
    ):
        unavailable = await service.checkpoint(p, job_id, record)
        assert unavailable["available"] is False and unavailable["reason"] == reason
    assert (await service.search(p, "job_missing_sha"))["items"] == []

    cross_project = await service.search(principal(project_id="proj-b"), "job_forge_42")
    assert all(item["record_id"] != verified["record_id"] for item in cross_project["items"])


async def test_revocation_yields_zero_content_counts_and_citations(service: MemoryService) -> None:
    p = principal()
    record_id = await add_active(service, p, "secret", "Private pilot decision", SECRET_TEXT)
    await service.project_pending()
    revoked = principal(roles=frozenset())

    search = await service.search(revoked, "pilot decision")
    detail = await service.get(revoked, record_id)
    listed = await service.list_records(revoked)
    exported = await service.export_bundle(revoked)
    context = await service.agent_context(revoked, "pilot decision")

    assert search["items"] == [] and search["retrieval_status"] == "no_results"
    assert detail is None and listed["count"] == 0 and listed["items"] == []
    assert exported["manifest"]["items"] == [] and exported["files"] == {}
    assert context["items"] == [] and context["citation_count"] == 0
    assert SECRET_TEXT not in str((search, detail, listed, exported, context))
    with pytest.raises(MemoryDeniedError):
        await service.propose(revoked, "denied", "decision", "x", "y", [])


async def test_markdown_export_import_round_trip_with_revision_cas(
    service: MemoryService, tmp_path: Path
) -> None:
    p = principal()
    record_id = await add_active(service, p, "round", "Storage decision", "Use the object store.")
    await service.revise(
        p, record_id, "round-rev", 2, body_md="Use the object store for the pilot."
    )
    await service.project_pending()

    bundle = await service.export_bundle(p)
    manifest = bundle["manifest"]
    item = manifest["items"][0]
    text = bundle["files"][item["path"]]
    assert item["revision"] == 3 and manifest["count"] == 1
    assert item["digest"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert text.startswith("---\nschema: agency-memory/v1\n")
    assert "revision: 3\n" in text and "'" in text
    assert item["digest"] not in text

    target = MemoryService(str(tmp_path / "target.db"), tmp_path / "target_md")
    await target.initialize()
    try:
        preview = await target.import_preview(p, bundle)
        assert preview["conflicts"] == [] and preview["preview_hash"]
        applied = await target.import_apply(p, "import-1", preview["preview_hash"], bundle)
        assert applied["applied"] == [record_id] and applied["revisions"] == [3]
        imported = await target.get(p, record_id)
        assert imported is not None and imported["revision"] == 3
        assert imported["body_md"] == "Use the object store for the pilot."
        assert await target.project_pending() == {
            "processed": 1,
            "published": 1,
            "cleaned": 0,
            "conflicts": 0,
            "failed": 0,
        }
        replay = await target.import_apply(p, "import-1", preview["preview_hash"], bundle)
        assert replay == applied
        with pytest.raises(MemoryConflictError):
            await target.import_apply(p, "import-2", preview["preview_hash"], bundle)
    finally:
        await target.close()

    with pytest.raises(MemoryConflictError) as conflict:
        await service.revise(p, record_id, "stale-cas", 1, body_md="should not land")
    assert conflict.value.record is not None
    assert conflict.value.record["revision"] == 3


async def test_export_without_source_refs_round_trips(service: MemoryService) -> None:
    """A record with no sources renders no sources block; import must accept it."""
    p = principal()
    proposed = await service.propose(
        p, "no-sources", "fact", "No sources", "Body only.", [], "private"
    )
    await service.approve(p, proposed["record_id"], "no-sources-approve", 1)
    bundle = await service.export_bundle(p)
    item = bundle["manifest"]["items"][0]
    assert "sources:" not in bundle["files"][item["path"]]
    preview = await service.import_preview(p, bundle)
    assert preview["conflicts"] == []


async def test_bundle_path_escape_is_refused(service: MemoryService) -> None:
    p = principal()
    text = "not allowed"
    bundle = {
        "schema": "agency-memory-bundle/v1",
        "manifest": {
            "workspace_id": WS,
            "items": [
                {
                    "id": "mem_escape",
                    "revision": 1,
                    "path": "workspaces/ws-alpha/../../evil.md",
                    "digest": hashlib.sha256(text.encode()).hexdigest(),
                }
            ],
        },
        "files": {"workspaces/ws-alpha/../../evil.md": text},
    }
    with pytest.raises(MemoryValidationError):
        await service.import_preview(p, bundle)
    assert not (service.markdown_root.parent / "evil.md").exists()


async def test_tombstone_is_not_revived_after_retry(service: MemoryService) -> None:
    p = principal()
    record_id = await add_active(service, p, "tomb", "Forgotten decision", "Delete this.")
    bundle = await service.export_bundle(p)
    await service.withdraw(p, record_id, "withdraw-1", 2)
    replay = await service.withdraw(p, record_id, "withdraw-1", 2)
    assert replay["lifecycle"] == "withdrawn" and replay["withdrawn"] is True
    with pytest.raises(MemoryConflictError):
        await service.withdraw(p, record_id, "withdraw-2", 2)
    assert await service.get(p, record_id) is None
    assert (await service.search(p, "Forgotten decision"))["items"] == []
    await service.project_pending()
    assert list(service.markdown_root.rglob("*.md")) == []

    preview = await service.import_preview(p, bundle)
    assert any(conflict["reason"] == "tombstoned" for conflict in preview["conflicts"])
    with pytest.raises(MemoryConflictError):
        await service.import_apply(p, "revive", preview["preview_hash"], bundle)


async def test_conflicting_external_edit_is_preserved(service: MemoryService) -> None:
    p = principal()
    record_id = await add_active(service, p, "edit", "Storage decision", "Use the object store.")
    await service.project_pending()
    path = next(service.markdown_root.rglob("*.md"))
    original = path.read_text(encoding="utf-8")
    edited = original.replace("object store", "externally edited store") + "\nExternal edit line.\n"
    path.write_bytes(edited.encode("utf-8"))

    await service.revise(p, record_id, "edit-rev", 2, body_md="New managed revision.")
    detail = await service.get(p, record_id)
    assert detail is not None and detail["markdown_status"] == "conflict"
    assert path.read_text(encoding="utf-8") == edited

    base_digest = hashlib.sha256(edited.encode("utf-8")).hexdigest()
    await service.revise(
        p, record_id, "edit-resolve", 3, body_md="Imported external edit.", base_digest=base_digest
    )
    resolved = await service.project_pending()
    assert resolved["published"] == 1
    assert "Imported external edit." in path.read_text(encoding="utf-8")
    detail = await service.get(p, record_id)
    assert detail is not None and detail["revision"] == 4 and detail["markdown_status"] == "ready"


async def test_interruption_around_rename_reconciles_to_one_revision(
    service: MemoryService, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal()
    record_id = await add_active(
        service, p, "crash", "Crash decision", "Publication must be idempotent."
    )
    real_replace = md.os.replace

    def after_rename(*args: Any, **kwargs: Any) -> None:
        real_replace(*args, **kwargs)
        raise OSError("simulated crash after rename")

    monkeypatch.setattr(md.os, "replace", after_rename)
    first = await service.project_pending()
    assert first["failed"] == 1
    monkeypatch.setattr(md.os, "replace", real_replace)
    second = await service.project_pending()
    assert second["published"] == 1

    def before_rename(*args: Any, **kwargs: Any) -> None:
        raise OSError("simulated crash before rename")

    record_id_two = await add_active(service, p, "crash2", "Second crash", "Retry publishes once.")
    monkeypatch.setattr(md.os, "replace", before_rename)
    assert (await service.project_pending())["failed"] == 1
    monkeypatch.setattr(md.os, "replace", real_replace)
    assert (await service.project_pending())["published"] == 1

    files = list(service.markdown_root.rglob("*.md"))
    assert len(files) == 2
    assert not list(service.markdown_root.rglob(".tmp-*"))
    assert (await service.get(p, record_id))["revision"] == 2
    assert (await service.get(p, record_id_two))["revision"] == 2
    health = await service.health()
    assert health["db"] is True and health["fts"] is True
