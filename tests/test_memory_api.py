"""Hermetic HTTP tests for the owner-scoped Agency Memory Service API."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.prototype import workspaces_api
from agency.prototype.app import create_app
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

OWNER_TOKEN = "SYNTHETIC_MEMORY_OWNER_TOKEN_32_CHARS"
OTHER_TOKEN = "SYNTHETIC_MEMORY_OTHER_TOKEN_32_CHARS"
BODY = "Use the object store for BRIDGE-314."


def _auth(owner_id: str, subject: str, token: str) -> OwnerAuthenticator:
    return OwnerAuthenticator(owner_id=owner_id, subject_id=subject, bearer_secret=SecretStr(token))


@pytest.fixture
async def api(concrete, tmp_path: Path):
    c = concrete
    pilot = make_service(c)
    app = create_app(c["butler"], pilot=pilot, authenticator=_auth("owner", "subject", OWNER_TOKEN))
    app.state.memory_db_path = str(tmp_path / "memory.db")
    app.state.memory_markdown_root = str(tmp_path / "markdown")
    async with (
        app.router.lifespan_context(app),
        c["client"](transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, c, app, tmp_path


async def _propose(client, request_id: str = "proposal-1", title: str = "Storage decision"):
    return await client.post(
        "/api/pilot/memory/proposals",
        json={
            "request_id": request_id,
            "kind": "decision",
            "title": title,
            "body_md": BODY,
            "source_refs": [{"kind": "message", "id": "msg_842"}],
        },
    )


async def test_scoped_search_and_get(api):
    client, c, _app, _ = api
    made = await _propose(client)
    assert made.status_code == 200, made.text
    rid = made.json()["record_id"]
    assert made.json()["revision"] == 1 and made.json()["lifecycle"] == "proposed"
    pending = await client.post("/api/pilot/memory/search", json={"query": "BRIDGE-314"})
    assert [(row["record_id"], row["lifecycle"]) for row in pending.json()["items"]] == [
        (rid, "proposed")
    ]
    lexical = await client.post("/api/pilot/memory/search", json={"query": "object store"})
    assert lexical.json()["items"] == []
    got = await client.get(f"/api/pilot/memory/records/{rid}")
    assert got.status_code == 200 and got.json()["body_md"] == BODY
    assert got.json()["source_refs"] == [{"kind": "message", "id": "msg_842"}]

    approved = await client.post(
        f"/api/pilot/memory/records/{rid}/approve",
        json={"request_id": "approve-1", "expected_revision": 1},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["revision"] == 2

    lexical = await client.post("/api/pilot/memory/search", json={"query": "object store"})
    assert lexical.status_code == 200, lexical.text
    assert [row["record_id"] for row in lexical.json()["items"]] == [rid]
    assert lexical.json()["retrieval_status"] == "ok"
    exact = await client.post("/api/pilot/memory/search", json={"query": "BRIDGE-314"})
    assert rid in [row["record_id"] for row in exact.json()["items"]], exact.text
    wrong_kind = await client.post(
        "/api/pilot/memory/search", json={"query": "object", "kind": "fact"}
    )
    assert wrong_kind.json()["items"] == []
    assert (await client.get("/api/pilot/memory/health")).json()["db"] is True
    assert c["requests"] == []


async def test_cas_approve_revise_and_stale_conflict(api):
    client, *_ = api
    rid = (await _propose(client, "cas-proposal")).json()["record_id"]
    approved = await client.post(
        f"/api/pilot/memory/records/{rid}/approve",
        json={"request_id": "cas-approve", "expected_revision": 1},
    )
    assert approved.status_code == 200 and approved.json()["revision"] == 2
    revised = await client.post(
        f"/api/pilot/memory/records/{rid}/revise",
        json={"request_id": "cas-revise", "expected_revision": 2, "body_md": "New body."},
    )
    assert revised.status_code == 200, revised.text
    assert revised.json()["revision"] == 3

    stale = await client.post(
        f"/api/pilot/memory/records/{rid}/revise",
        json={"request_id": "cas-stale", "expected_revision": 2, "body_md": "STALE_SECRET_BODY"},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "conflict"
    assert stale.json()["record"]["revision"] == 3
    assert "STALE_SECRET_BODY" not in stale.text

    replay = await client.post(
        f"/api/pilot/memory/records/{rid}/revise",
        json={"request_id": "cas-revise", "expected_revision": 2, "body_md": "New body."},
    )
    assert replay.status_code == 200 and replay.json()["revision"] == 3


async def test_other_owner_and_workspace_are_scoped_out(api, monkeypatch):
    client, c, app, _ = api
    rid = (await _propose(client, "iso-proposal")).json()["record_id"]

    monkeypatch.setattr(app.state, "owner_authenticator", _auth("other", "other-sub", OTHER_TOKEN))
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    assert (await client.get(f"/api/pilot/memory/records/{rid}")).status_code == 404
    assert (await client.get(f"/api/pilot/memory/records/{rid}/markdown")).status_code == 404
    search = await client.post("/api/pilot/memory/search", json={"query": "object store"})
    assert search.json()["items"] == []
    exported = await client.post("/api/pilot/memory/exports", json={})
    assert exported.json()["manifest"]["count"] == 0

    # A verified human session can use only its own, verified workspace.
    store = workspaces_api.WorkspaceStore()
    store.add_human("alice", "synthetic-secret", "Alice")
    store.add_workspace("ws_alice", "Alice", "alice")
    store.add_member("ws_alice", "alice", "Administrator")
    session = store.open_session("alice")
    app.state.workspaces_store = store
    app.state.owner_authenticator = _auth("owner", "subject", OWNER_TOKEN)
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"
    client.headers["Cookie"] = f"{workspaces_api.COOKIE_NAME}={session.token}"
    assert (
        await client.get(f"/api/pilot/memory/records/{rid}?workspace_id=ws_alice")
    ).status_code == 404

    own = await client.post(
        "/api/pilot/memory/proposals?workspace_id=ws_alice",
        json={
            "request_id": "ws-proposal",
            "kind": "fact",
            "title": "Alice note",
            "body_md": BODY,
            "source_refs": [],
        },
    )
    assert own.status_code == 200, own.text
    own_rid = own.json()["record_id"]
    visible = await client.get(f"/api/pilot/memory/records/{own_rid}?workspace_id=ws_alice")
    assert visible.status_code == 200 and visible.json()["title"] == "Alice note"
    assert (await client.get(f"/api/pilot/memory/records/{own_rid}")).status_code == 404
    assert c["requests"] == []


async def test_markdown_download_reauthorizes_and_reports_lag(api, monkeypatch):
    client, _c, app, _ = api
    rid = (await _propose(client, "md-proposal")).json()["record_id"]
    before = await client.get(f"/api/pilot/memory/records/{rid}/markdown")
    assert before.status_code == 200 and before.json()["markdown"] is None
    assert before.json()["projection_lag"] is True

    assert (
        await client.post(
            f"/api/pilot/memory/records/{rid}/approve",
            json={"request_id": "md-approve", "expected_revision": 1},
        )
    ).status_code == 200
    assert (await app.state.memory_service.project_pending())["published"] >= 1
    md = await client.get(f"/api/pilot/memory/records/{rid}/markdown")
    assert md.status_code == 200 and md.json()["projection_lag"] is False
    assert md.json()["markdown_status"] == "ready"
    assert "schema: agency-memory/v1" in md.json()["markdown"]
    assert BODY in md.json()["markdown"]

    monkeypatch.setattr(app.state, "owner_authenticator", _auth("other", "other-sub", OTHER_TOKEN))
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    assert (await client.get(f"/api/pilot/memory/records/{rid}/markdown")).status_code == 404

    app.state.owner_authenticator = _auth("owner", "subject", OWNER_TOKEN)
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"
    wd = await client.post(
        f"/api/pilot/memory/records/{rid}/withdraw",
        json={"request_id": "md-withdraw", "expected_revision": 2},
    )
    assert wd.status_code == 200, wd.text
    assert (await client.get(f"/api/pilot/memory/records/{rid}/markdown")).status_code == 404


async def test_export_import_round_trip(api):
    client, c, app, tmp = api
    rid = (await _propose(client, "x-proposal")).json()["record_id"]
    assert (
        await client.post(
            f"/api/pilot/memory/records/{rid}/approve",
            json={"request_id": "x-approve", "expected_revision": 1},
        )
    ).status_code == 200
    exported = await client.post("/api/pilot/memory/exports", json={"record_ids": [rid]})
    assert exported.status_code == 200, exported.text
    bundle = exported.json()
    assert bundle["manifest"]["count"] == 1
    assert str(tmp) not in exported.text and "SYNTHETIC" not in exported.text
    assert re.fullmatch(
        r"workspaces/[^/\\]+/records/[^/\\]+\.md", bundle["manifest"]["items"][0]["path"]
    )

    second = tmp / "second"
    app2 = create_app(
        c["butler"], pilot=c["service"], authenticator=_auth("owner", "subject", OWNER_TOKEN)
    )
    app2.state.memory_db_path = str(second / "memory.db")
    app2.state.memory_markdown_root = str(second / "markdown")
    async with (
        app2.router.lifespan_context(app2),
        c["client"](transport=ASGITransport(app=app2), base_url="http://127.0.0.1") as client2,
    ):
        client2.headers.update(
            {
                "Authorization": f"Bearer {OWNER_TOKEN}",
                "X-Prototype-CSRF": app2.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        preview = await client2.post("/api/pilot/memory/imports/preview", json={"bundle": bundle})
        assert preview.status_code == 200, preview.text
        assert preview.json()["conflicts"] == []
        digest = preview.json()["preview_hash"]
        bad = await client2.post(
            "/api/pilot/memory/imports/apply",
            json={
                "request_id": "bad-hash",
                "preview_hash": "0" * 64,
                "bundle": bundle,
            },
        )
        assert bad.status_code == 409
        applied = await client2.post(
            "/api/pilot/memory/imports/apply",
            json={
                "request_id": "apply-1",
                "preview_hash": digest,
                "bundle": bundle,
            },
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["applied"] == [rid]
        got = await client2.get(f"/api/pilot/memory/records/{rid}")
        assert got.status_code == 200 and got.json()["title"] == "Storage decision"
        assert app.state.memory_service is not app2.state.memory_service


async def test_disabled_service_is_honest_503(api):
    client, _c, app, _ = api
    app.state.memory_disabled = True
    for path in ("/api/pilot/memory/health", "/api/pilot/memory/records/anything"):
        response = await client.get(path)
        assert response.status_code == 503, response.text
        assert response.json()["code"] == "disabled"
    assert (await client.post("/api/pilot/memory/search", json={"query": "x"})).status_code == 503


async def test_owner_guard_and_bounded_input(api):
    client, c, _app, _ = api
    client.headers.pop("Authorization")
    assert (await client.get("/api/pilot/memory/health")).status_code == 401
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"

    payload = {
        "request_id": "guard",
        "kind": "decision",
        "title": "t",
        "body_md": "b",
        "source_refs": [],
    }
    assert (
        await client.post("/api/pilot/memory/proposals", json={**payload, "principal": "forged"})
    ).status_code == 422
    assert (
        await client.post(
            "/api/pilot/memory/proposals", json=payload, headers={"X-Prototype-CSRF": "wrong"}
        )
    ).status_code == 403
    oversized = await client.post(
        "/api/pilot/memory/proposals",
        content=b'{"body_md":"' + b"x" * 33000 + b'"}',
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413
    assert c["requests"] == []


async def test_checkpoint_relation_api(api):
    from agency.memory.service.models import MemoryPrincipal
    from tests.test_memory_service_core import forge_record

    client, _, app, _ = api
    did = (await _propose(client)).json()["record_id"]
    url = "/api/pilot/memory/records/"
    await client.post(
        url + did + "/approve", json={"request_id": "approve-decision", "expected_revision": 1}
    )
    view = (await client.get(url + did)).json()
    p = MemoryPrincipal("owner", "owner", view["workspace_id"], roles=frozenset({"owner"}))
    cp = await app.state.memory_service.checkpoint(p, "job_forge_42", forge_record())
    path = url + cp["record_id"] + "/implements"
    body = {"checkpoint_revision": 1, "decision_id": did, "decision_revision": 2}
    assert (await client.post(path, json={**body, "decision_revision": 1})).status_code == 404
    response = await client.post(path, json=body)
    assert response.status_code == 200, response.text
    result = await client.post("/api/pilot/memory/search", json={"query": "implemented_by " + did})
    assert result.json()["items"][0]["relation"] == response.json()
