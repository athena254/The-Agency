"""Hermetic route tests for the separate human session and workspace boundary."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.prototype.workspaces_api import (
    AGENT_INTAKE,
    COOKIE_NAME,
    FORGE_SHIP,
    PEER_GOVERNANCE,
    WorkspaceStore,
    router,
    workspaces_error_handler,
)

OWNER_BEARER = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
ALICE_SECRET = "alice-long-secret-value"
BOB_SECRET = "bob-long-secret-value"
DAVE_SECRET = "dave-long-secret-value"
CAROL_SECRET = "carol-long-secret-value"
ERIN_SECRET = "erin-long-secret-value"

MANAGE_ACTIONS = {
    "workspace.view",
    "members.manage",
    "connectors.manage",
    "work.submit",
    "work.manage",
    "resource.share",
}


class Harness:
    def __init__(self, app: FastAPI, store: WorkspaceStore) -> None:
        self.app = app
        self.store = store

    def client(self) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=self.app), base_url="http://127.0.0.1")


@pytest.fixture
def harness() -> Harness:
    app = FastAPI()
    app.include_router(router)
    app.add_exception_handler(PilotError, workspaces_error_handler)
    store = WorkspaceStore()
    app.state.workspaces_store = store
    for human_id, secret, label in (
        ("alice", ALICE_SECRET, "Alice"),
        ("bob", BOB_SECRET, "Bob"),
        ("dave", DAVE_SECRET, "Dave"),
        ("carol", CAROL_SECRET, "Carol"),
        ("erin", ERIN_SECRET, "Erin"),
    ):
        store.add_human(human_id, secret, label)
    store.add_workspace("ws-alpha", "Alpha", "alice")
    store.add_workspace("ws-beta", "Beta", "carol")
    store.add_member("ws-alpha", "alice", "Administrator")
    store.add_member("ws-alpha", "bob", "Operator")
    store.add_member("ws-alpha", "dave", "Viewer")
    store.add_member("ws-beta", "carol", "Administrator")
    store.add_connector(
        "ws-alpha",
        "conn-codex",
        name="Codex instance",
        connector_type="codex",
        status="active",
        secret="never-displayed",
    )
    return Harness(app, store)


async def sign_in(client: AsyncClient, human_id: str, secret: str) -> Any:
    response = await client.post(
        "/api/workspaces/session", json={"human_id": human_id, "secret": secret}
    )
    assert response.status_code == 200, response.text
    return response


async def test_human_sessions_are_distinct_revocable_and_secret_free(harness: Harness) -> None:
    async with harness.client() as alice_one, harness.client() as alice_two, harness.client() as anon:
        bad = await anon.post(
            "/api/workspaces/session", json={"human_id": "alice", "secret": "wrong-secret"}
        )
        assert bad.status_code == 401 and bad.json()["code"] == "unauthorized"

        first = await sign_in(alice_one, "alice", ALICE_SECRET)
        second = await sign_in(alice_two, "alice", ALICE_SECRET)
        token_one = str(first.cookies[COOKIE_NAME])
        token_two = str(second.cookies[COOKIE_NAME])
        assert token_one != token_two

        body = first.json()["session"]
        assert set(body) == {"id", "human_id", "created_at", "expires_at"}
        assert body["human_id"] == "alice" and body["id"] != token_one
        for secret in (ALICE_SECRET, OWNER_BEARER, token_one):
            assert secret not in first.text
        assert "HttpOnly" in first.headers["set-cookie"]
        assert "SameSite=strict" in first.headers["set-cookie"]
        assert first.headers["cache-control"] == "no-store"

        assert (await anon.get("/api/workspaces")).status_code == 401
        bearer_only = await anon.get(
            "/api/workspaces", headers={"Authorization": f"Bearer {OWNER_BEARER}"}
        )
        assert bearer_only.status_code == 401 and OWNER_BEARER not in bearer_only.text

        assert [row["id"] for row in (await alice_one.get("/api/workspaces")).json()["workspaces"]] == [
            "ws-alpha"
        ]
        assert [row["id"] for row in (await alice_two.get("/api/workspaces")).json()["workspaces"]] == [
            "ws-alpha"
        ]

        signed_out = await alice_one.request("DELETE", "/api/workspaces/session")
        assert signed_out.status_code == 200
        assert signed_out.json()["signed_out"] is True and token_one not in signed_out.text
        async with harness.client() as replay_client:
            replay_client.cookies.set(COOKIE_NAME, token_one)
            replay = await replay_client.get("/api/workspaces")
        assert replay.status_code == 401
        assert (await alice_two.get("/api/workspaces")).status_code == 200

    account = harness.store.humans["alice"]
    assert ALICE_SECRET not in repr(account)
    assert ALICE_SECRET not in str(harness.store.__dict__)
    assert account.secret_hash != ALICE_SECRET.encode()


async def test_roles_members_context_and_explicit_approvals(harness: Harness) -> None:
    async with (
        harness.client() as alice,
        harness.client() as dave,
        harness.client() as outsider,
    ):
        await sign_in(alice, "alice", ALICE_SECRET)
        await sign_in(dave, "dave", DAVE_SECRET)
        await sign_in(outsider, "erin", ERIN_SECRET)

        context = (await alice.get("/api/workspaces/ws-alpha/context")).json()
        assert context["selected_workspace_id"] == "ws-alpha"
        assert context["role"] == "Administrator"
        assert MANAGE_ACTIONS <= set(context["available_actions"])
        assert not ({FORGE_SHIP, PEER_GOVERNANCE, AGENT_INTAKE} & set(context["available_actions"]))
        assert context["member_summary"] == {
            "total": 3,
            "by_role": {"Administrator": 1, "Operator": 1, "Viewer": 1},
        }
        assert context["connectors"] == [
            {
                "id": "conn-codex",
                "name": "Codex instance",
                "connector_type": "codex",
                "status": "active",
            }
        ]
        assert "never-displayed" not in str(context)
        assert set(context["workspace"]) == {
            "id",
            "name",
            "role",
            "available_actions",
            "member_count",
            "connector_count",
        }

        viewer_context = (await dave.get("/api/workspaces/ws-alpha/context")).json()
        assert viewer_context["available_actions"] == ["workspace.view"]
        assert len((await dave.get("/api/workspaces/ws-alpha/members")).json()["members"]) == 3

        forbidden = await dave.post(
            "/api/workspaces/ws-alpha/members", json={"human_id": "bob", "role": "Administrator"}
        )
        assert forbidden.status_code == 403 and forbidden.json()["code"] == "forbidden"
        assert (
            await outsider.get("/api/workspaces/ws-alpha/members")
        ).status_code == 404
        assert (
            await outsider.post(
                "/api/workspaces/ws-alpha/members",
                json={"human_id": "bob", "role": "Viewer"},
            )
        ).status_code == 404

        added = await alice.post(
            "/api/workspaces/ws-alpha/members", json={"human_id": "carol", "role": "Viewer"}
        )
        assert added.status_code == 201 and added.json()["member_count"] == 4
        protected = await alice.post(
            "/api/workspaces/ws-alpha/members", json={"human_id": "alice", "role": "Viewer"}
        )
        assert protected.status_code == 409

        removed = await alice.request(
            "DELETE", "/api/workspaces/ws-alpha/members", json={"human_id": "dave"}
        )
        assert removed.status_code == 200 and removed.json()["removed"] is True
        assert (await dave.get("/api/workspaces/ws-alpha")).status_code == 404
        assert (await dave.get("/api/workspaces/ws-alpha/context")).status_code == 404
        assert (await dave.get("/api/workspaces")).json()["workspaces"] == []

        harness.store.grant("alice", "ws-alpha", FORGE_SHIP, "*")
        granted = set((await alice.get("/api/workspaces/ws-alpha/context")).json()["available_actions"])
        assert FORGE_SHIP in granted and PEER_GOVERNANCE not in granted
        assert AGENT_INTAKE not in granted


def _seed_resources(harness: Harness) -> dict[str, str]:
    store = harness.store
    memory = store.add_resource(
        "ws-alpha", "memory", "Private note", owner_human_id="alice", payload={"content": "secret"}
    )
    artifact = store.add_resource(
        "ws-alpha",
        "artifact",
        "Private artifact",
        owner_human_id="alice",
        payload={"content": "secret"},
    )
    thread = store.add_resource(
        "ws-alpha",
        "thread",
        "Shared research",
        owner_human_id="alice",
        visibility="workspace",
        payload={
            "participant_agent_ids": ["research"],
            "links": [{"kind": "memory", "id": memory.id}],
        },
    )
    beta = store.add_resource("ws-beta", "thread", "Beta private", owner_human_id="carol")
    task = store.add_resource(
        "ws-alpha",
        "task",
        "Shared task",
        owner_human_id="alice",
        visibility="members",
        shared_with=("bob",),
        payload={
            "links": [
                {"kind": "memory", "id": memory.id},
                {"kind": "artifact", "id": artifact.id},
                {"kind": "thread", "id": thread.id},
                {"kind": "thread", "id": beta.id},
            ]
        },
    )
    pilot = store.add_resource(
        "ws-alpha", "pilot_record", "Migrated owner thread", owner_human_id="owner"
    )
    return {
        "memory": memory.id,
        "artifact": artifact.id,
        "thread": thread.id,
        "task": task.id,
        "pilot": pilot.id,
        "beta": beta.id,
    }


async def test_visibility_lists_counts_cursors_and_link_rechecks(harness: Harness) -> None:
    ids = _seed_resources(harness)
    async with (
        harness.client() as alice,
        harness.client() as bob,
        harness.client() as dave,
        harness.client() as outsider,
    ):
        await sign_in(alice, "alice", ALICE_SECRET)
        await sign_in(bob, "bob", BOB_SECRET)
        await sign_in(dave, "dave", DAVE_SECRET)
        await sign_in(outsider, "erin", ERIN_SECRET)

        alice_list = (await alice.get("/api/workspaces/ws-alpha/resources")).json()
        assert alice_list["count"] == 4
        assert {row["id"] for row in alice_list["resources"]} == {
            ids["memory"],
            ids["artifact"],
            ids["thread"],
            ids["task"],
        }
        assert ids["pilot"] not in str(alice_list) and ids["beta"] not in str(alice_list)

        bob_list = (await bob.get("/api/workspaces/ws-alpha/resources")).json()
        assert {row["id"] for row in bob_list["resources"]} == {ids["thread"], ids["task"]}
        assert bob_list["count"] == 2
        for hidden_id, hidden_title in (
            (ids["memory"], "Private note"),
            (ids["artifact"], "Private artifact"),
            (ids["pilot"], "Migrated owner thread"),
        ):
            assert hidden_id not in str(bob_list) and hidden_title not in str(bob_list)

        dave_list = (await dave.get("/api/workspaces/ws-alpha/resources")).json()
        assert [row["id"] for row in dave_list["resources"]] == [ids["thread"]]
        assert dave_list["count"] == 1
        assert ids["task"] not in str(dave_list) and "Shared task" not in str(dave_list)

        assert (
            await outsider.get("/api/workspaces/ws-alpha/resources")
        ).status_code == 404
        assert (
            await outsider.get(f"/api/workspaces/ws-alpha/resources/thread/{ids['thread']}")
        ).status_code == 404

        page_one = (await alice.get("/api/workspaces/ws-alpha/resources?limit=2")).json()
        assert len(page_one["resources"]) == 2 and isinstance(page_one["next_cursor"], str)
        page_two = (
            await alice.get(
                f"/api/workspaces/ws-alpha/resources?limit=2&cursor={page_one['next_cursor']}"
            )
        ).json()
        assert len(page_two["resources"]) == 2 and page_two["next_cursor"] is None
        assert {row["id"] for row in page_one["resources"]} & {
            row["id"] for row in page_two["resources"]
        } == set()
        assert (await alice.get("/api/workspaces/ws-alpha/resources?cursor=forged")).status_code == 422

        bob_page = (await bob.get("/api/workspaces/ws-alpha/resources?limit=1")).json()
        assert isinstance(bob_page["next_cursor"], str)
        assert (
            await alice.get(
                f"/api/workspaces/ws-alpha/resources?cursor={bob_page['next_cursor']}"
            )
        ).status_code == 422
        assert (
            await alice.get(
                f"/api/workspaces/ws-beta/resources?cursor={page_one['next_cursor']}"
            )
        ).status_code == 404

        assert (
            await alice.get(
                f"/api/workspaces/ws-alpha/resources/thread/{ids['beta']}"
            )
        ).status_code == 404
        assert (
            await alice.get(
                f"/api/workspaces/ws-beta/resources/thread/{ids['thread']}"
            )
        ).status_code == 404
        assert (
            await alice.get(
                f"/api/workspaces/ws-alpha/resources/memory/{ids['thread']}"
            )
        ).status_code == 404

        bob_task = (
            await bob.get(f"/api/workspaces/ws-alpha/resources/task/{ids['task']}")
        ).json()
        assert [link["id"] for link in bob_task["links"]] == [ids["thread"]]
        assert ids["memory"] not in str(bob_task) and ids["artifact"] not in str(bob_task)
        assert ids["beta"] not in str(bob_task) and "Beta private" not in str(bob_task)
        bob_thread = (
            await bob.get(f"/api/workspaces/ws-alpha/resources/thread/{ids['thread']}")
        ).json()
        assert bob_thread["links"] == []
        assert bob_thread["payload"]["participant_agent_ids"] == ["research"]
        assert ids["memory"] not in str(bob_thread)
        assert (
            await bob.get(f"/api/workspaces/ws-alpha/resources/memory/{ids['memory']}")
        ).status_code == 404
        assert (
            await dave.get(f"/api/workspaces/ws-alpha/resources/task/{ids['task']}")
        ).status_code == 404


async def test_shares_require_reason_attribution_and_recheck(harness: Harness) -> None:
    ids = _seed_resources(harness)
    async with (
        harness.client() as alice,
        harness.client() as bob,
        harness.client() as dave,
        harness.client() as outsider,
    ):
        await sign_in(alice, "alice", ALICE_SECRET)
        await sign_in(bob, "bob", BOB_SECRET)
        await sign_in(dave, "dave", DAVE_SECRET)
        await sign_in(outsider, "erin", ERIN_SECRET)

        viewer_share = await dave.post(
            "/api/workspaces/ws-alpha/shares",
            json={
                "resource": {"kind": "thread", "id": ids["thread"]},
                "visibility": "members",
                "shared_with": ["dave"],
                "reason": "review",
            },
        )
        assert viewer_share.status_code == 403
        assert (
            await outsider.post(
                "/api/workspaces/ws-alpha/shares",
                json={
                    "resource": {"kind": "thread", "id": ids["thread"]},
                    "visibility": "workspace",
                    "reason": "review",
                },
            )
        ).status_code == 404

        shared = await bob.post(
            "/api/workspaces/ws-alpha/shares",
            json={
                "resource": {"kind": "thread", "id": ids["thread"]},
                "visibility": "members",
                "shared_with": ["dave"],
                "reason": "joint review",
            },
        )
        assert shared.status_code == 201, shared.text
        record = shared.json()
        assert set(record) == {
            "id",
            "resource",
            "visibility",
            "shared_with",
            "reason",
            "shared_by",
            "created_at",
        }
        assert record["shared_by"] == "bob" and record["reason"] == "joint review"
        assert (await dave.get(f"/api/workspaces/ws-alpha/resources/thread/{ids['thread']}")).status_code == 200

        for body, expected in (
            (
                {
                    "resource": {"kind": "thread", "id": ids["thread"]},
                    "visibility": "workspace",
                },
                422,
            ),
            (
                {
                    "resource": {"kind": "thread", "id": ids["thread"]},
                    "visibility": "public",
                    "reason": "x",
                },
                422,
            ),
            (
                {
                    "resource": {"kind": "thread", "id": ids["thread"]},
                    "visibility": "members",
                    "shared_with": ["erin"],
                    "reason": "x",
                },
                422,
            ),
            (
                {
                    "resource": {"kind": "memory", "id": "res_missing"},
                    "visibility": "workspace",
                    "reason": "x",
                },
                404,
            ),
            (
                {
                    "resource": {"kind": "thread", "id": ids["beta"]},
                    "visibility": "workspace",
                    "reason": "x",
                },
                404,
            ),
        ):
            response = await alice.post("/api/workspaces/ws-alpha/shares", json=body)
            assert response.status_code == expected, (body, response.text)

        private = await alice.post(
            "/api/workspaces/ws-alpha/shares",
            json={
                "resource": {"kind": "thread", "id": ids["thread"]},
                "visibility": "private",
                "reason": "scope closed",
            },
        )
        assert private.status_code == 201
        assert (
            await dave.get(f"/api/workspaces/ws-alpha/resources/thread/{ids['thread']}")
        ).status_code == 404
        dave_shares = (await dave.get("/api/workspaces/ws-alpha/shares")).json()["shares"]
        assert all(record["resource"]["id"] != ids["thread"] for record in dave_shares)
        alice_shares = (await alice.get("/api/workspaces/ws-alpha/shares")).json()["shares"]
        assert {record["resource"]["id"] for record in alice_shares} == {ids["thread"]}


async def test_private_pilot_records_and_no_bearer_in_responses(harness: Harness) -> None:
    ids = _seed_resources(harness)
    async with harness.client() as alice, harness.client() as anon:
        session = await sign_in(alice, "alice", ALICE_SECRET)
        listed = (await alice.get("/api/workspaces/ws-alpha/resources")).text
        assert ids["pilot"] not in listed and "Migrated owner thread" not in listed
        opened = await alice.get(
            f"/api/workspaces/ws-alpha/resources/pilot_record/{ids['pilot']}"
        )
        assert opened.status_code == 404
        assert "Migrated owner thread" not in opened.text

        bearer_only = await anon.get(
            "/api/workspaces", headers={"Authorization": f"Bearer {OWNER_BEARER}"}
        )
        assert bearer_only.status_code == 401 and OWNER_BEARER not in bearer_only.text
        for value in (OWNER_BEARER, ALICE_SECRET, str(session.cookies[COOKIE_NAME])):
            assert value not in session.text
        assert session.headers.get("authorization") is None
        assert (await alice.get("/api/workspaces/ws-alpha/context")).headers.get(
            "authorization"
        ) is None


async def test_simultaneous_access_changes_never_leak(harness: Harness) -> None:
    ids = _seed_resources(harness)
    async with harness.client() as alice, harness.client() as bob:
        await sign_in(alice, "alice", ALICE_SECRET)
        await sign_in(bob, "bob", BOB_SECRET)

        revoked = asyncio.Event()

        async def reader() -> list[tuple[bool, str]]:
            seen: list[tuple[bool, str]] = []
            for _ in range(40):
                for response in (
                    await bob.get("/api/workspaces/ws-alpha/resources"),
                    await bob.get(f"/api/workspaces/ws-alpha/resources/thread/{ids['thread']}"),
                    await bob.get(f"/api/workspaces/ws-alpha/resources/task/{ids['task']}"),
                ):
                    seen.append((revoked.is_set(), response.text))
                await asyncio.sleep(0)
            return seen

        async def revoker() -> None:
            await asyncio.sleep(0)
            response = await alice.request(
                "DELETE", "/api/workspaces/ws-alpha/members", json={"human_id": "bob"}
            )
            assert response.status_code == 200, response.text
            revoked.set()

        seen, _ = await asyncio.gather(reader(), revoker())
        assert any(after for after, _ in seen) and any(not after for after, _ in seen)
        for after, text in seen:
            assert ids["memory"] not in text and ids["artifact"] not in text
            assert ids["pilot"] not in text and "Private note" not in text
            if after:
                assert ids["thread"] not in text and ids["task"] not in text
                assert "Shared task" not in text
        assert (await bob.get("/api/workspaces/ws-alpha/resources")).status_code == 404
