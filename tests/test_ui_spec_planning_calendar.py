"""Hermetic route tests for the owner planning board and calendar."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.prototype.app import create_app
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

OWNER_TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"


@pytest.fixture
async def ui_api(concrete):
    c = concrete
    service = make_service(c)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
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
        yield client, c, app


async def new_item(client, request_id="plan-1", **extra):
    return await client.post(
        "/api/pilot/planning-items",
        json={"request_id": request_id, "title": "Draft release notes", **extra},
    )


async def new_event(client, request_id="event-1", **extra):
    return await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": request_id,
            "title": "Review window",
            "all_day": True,
            "date": "2026-12-02",
            **extra,
        },
    )


async def test_planning_crud_cas_cursor_and_idempotency(ui_api):
    client, c, _ = ui_api
    first = await new_item(client, priority="high", due_date="2026-12-02")
    assert first.status_code == 202, first.text
    item = first.json()["item"]
    assert first.json()["replayed"] is False
    assert item["status"] == "backlog" and item["version"] == 1
    assert item["priority"] == "high" and item["due_date"] == "2026-12-02"
    assert set(item) == {
        "id",
        "title",
        "description",
        "status",
        "priority",
        "planned_agent_id",
        "due_date",
        "related_resource",
        "version",
        "created_at",
        "updated_at",
    }

    replay = await new_item(client, priority="high", due_date="2026-12-02")
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["item"] == item
    conflict = await new_item(client, priority="high", due_date="2026-12-03")
    assert conflict.status_code == 409 and conflict.json()["code"] == "conflict"
    assert "2026-12-03" not in conflict.text

    read = await client.get(f"/api/pilot/planning-items/{item['id']}")
    assert read.status_code == 200 and read.json() == item
    stale = await client.patch(
        f"/api/pilot/planning-items/{item['id']}",
        json={"version": 1, "status": "done"},
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["status"] == "done" and stale.json()["version"] == 2

    rejected = await client.patch(
        f"/api/pilot/planning-items/{item['id']}",
        json={"version": 1, "status": "ready"},
    )
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["item"]["status"] == "done"
    assert rejected.json()["item"]["version"] == 2
    assert rejected.json()["code"] == "conflict"

    bad_status = await client.patch(
        f"/api/pilot/planning-items/{item['id']}",
        json={"version": 2, "status": "running"},
    )
    assert bad_status.status_code == 422

    second = await new_item(client, "plan-2", title="Second")
    assert second.status_code == 202
    page1 = await client.get("/api/pilot/planning-items?limit=1")
    assert page1.status_code == 200
    body = page1.json()
    assert len(body["items"]) == 1 and isinstance(body["next_cursor"], str)
    page2 = await client.get(f"/api/pilot/planning-items?limit=1&cursor={body['next_cursor']}")
    assert page2.status_code == 200, page2.text
    assert [row["id"] for row in page2.json()["items"]] == [item["id"]]
    assert page2.json()["next_cursor"] is None
    forged = await client.get("/api/pilot/planning-items?cursor=not-a-cursor")
    assert forged.status_code == 422
    assert (await client.get("/api/pilot/tasks")).json() == {"tasks": []}
    assert c["requests"] == []


async def test_planning_guards_and_bounded_input(ui_api):
    client, c, app = ui_api
    client.headers.pop("Authorization")
    for path in ("/api/pilot/planning-items", "/api/pilot/planning-items/missing"):
        response = await client.get(path)
        assert response.status_code == 401 and response.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"

    missing_csrf = await client.post(
        "/api/pilot/planning-items",
        json={"request_id": "r", "title": "t"},
        headers={"X-Prototype-CSRF": "wrong"},
    )
    assert missing_csrf.status_code == 403
    foreign_origin = await client.post(
        "/api/pilot/planning-items",
        json={"request_id": "r", "title": "t"},
        headers={"Origin": "http://evil.invalid"},
    )
    assert foreign_origin.status_code == 403
    for payload, expected in (
        ({"request_id": "r", "title": "t", "principal": "forged"}, 422),
        ({"request_id": "r", "title": "x" * 201}, 422),
        ({"request_id": "r", "title": ""}, 422),
        ({"request_id": "r", "title": "t", "due_date": "2026-02-30"}, 422),
        ({"request_id": "r", "title": "t", "priority": "urgent"}, 422),
    ):
        response = await client.post("/api/pilot/planning-items", json=payload)
        assert response.status_code == expected, (payload, response.text)
    oversized = await client.post(
        "/api/pilot/planning-items",
        content=b'{"request_id":"r","title":"' + b"x" * 33000 + b'"}',
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413

    assert (await client.get("/api/pilot/planning-items/missing")).status_code == 404
    assert (
        await client.patch(
            "/api/pilot/planning-items/missing", json={"version": 1, "status": "done"}
        )
    ).status_code == 404
    assert app.state.planning_calendar_store.bucket("owner").items == {}
    assert c["requests"] == []


async def test_cross_owner_isolation(ui_api, monkeypatch):
    client, _c, app = ui_api
    created = await new_item(client)
    item_id = created.json()["item"]["id"]
    assert (await new_event(client)).status_code == 202
    event_id = (await new_event(client, "event-2", date="2026-12-03")).json()["event"]["id"]

    monkeypatch.setattr(
        app.state,
        "owner_authenticator",
        OwnerAuthenticator(
            owner_id="other",
            subject_id="subject-other",
            bearer_secret=SecretStr(OTHER_TOKEN),
        ),
    )
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    assert (await client.get("/api/pilot/planning-items")).json() == {
        "items": [],
        "next_cursor": None,
    }
    assert (await client.get(f"/api/pilot/planning-items/{item_id}")).status_code == 404
    assert (
        await client.patch(
            f"/api/pilot/planning-items/{item_id}", json={"version": 1, "status": "done"}
        )
    ).status_code == 404
    assert (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-31")).json()[
        "entries"
    ] == []
    assert (
        await client.request(
            "DELETE", f"/api/pilot/calendar/events/{event_id}", json={"version": 1}
        )
    ).status_code == 404
    other = await new_item(client, request_id="plan-1")
    assert other.status_code == 202
    assert other.json()["item"]["id"] != item_id


async def test_related_resource_owner_validation_on_write_and_read(ui_api, monkeypatch):
    client, _c, app = ui_api
    thread = await client.post(
        "/api/pilot/threads", json={"request_id": "thread-1", "title": "Linked"}
    )
    assert thread.status_code == 201, thread.text
    thread_id = thread.json()["thread"]["id"]
    thread_linked = await new_item(
        client, "thread-link", related_resource={"kind": "thread", "id": thread_id}
    )
    assert thread_linked.status_code == 202, thread_linked.text
    assert thread_linked.json()["item"]["related_resource"] == {
        "kind": "thread",
        "id": thread_id,
    }

    source = (await new_item(client, "source-item", title="Linked item")).json()["item"]
    linked = await new_item(
        client,
        "linked-item",
        related_resource={"kind": "planning_item", "id": source["id"]},
    )
    assert linked.status_code == 202, linked.text
    assert linked.json()["item"]["related_resource"] == {
        "kind": "planning_item",
        "id": source["id"],
    }
    item_id = linked.json()["item"]["id"]
    link_body = {"kind": "planning_item", "id": source["id"]}
    exact_replay = await new_item(client, "linked-item", related_resource=link_body)
    assert exact_replay.status_code == 200 and exact_replay.json()["replayed"] is True
    assert exact_replay.json()["item"]["related_resource"] == link_body
    del app.state.planning_calendar_store.bucket("owner").items[source["id"]]
    later_replay = await new_item(client, "linked-item", related_resource=link_body)
    assert later_replay.status_code == 200
    assert later_replay.json()["item"]["related_resource"] is None
    for link in (
        {"kind": "thread", "id": "foreign"},
        {"kind": "task", "id": "missing"},
        {"kind": "forge_job", "id": "missing"},
        {"kind": "planning_item", "id": "missing"},
        {"kind": "memory", "id": "x"},
    ):
        response = await new_item(client, f"link-{link['kind']}", related_resource=link)
        assert response.status_code == 422, (link, response.text)

    monkeypatch.setattr(
        app.state,
        "owner_authenticator",
        OwnerAuthenticator(
            owner_id="other",
            subject_id="subject-other",
            bearer_secret=SecretStr(OTHER_TOKEN),
        ),
    )
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    owner_items = app.state.planning_calendar_store.bucket("owner").items
    other_bucket = app.state.planning_calendar_store.bucket("other")
    other_bucket.items[item_id] = dict(owner_items[item_id])
    thread_item_id = thread_linked.json()["item"]["id"]
    other_bucket.items[thread_item_id] = dict(owner_items[thread_item_id])
    hidden = await client.get(f"/api/pilot/planning-items/{item_id}")
    assert hidden.status_code == 200 and hidden.json()["related_resource"] is None
    assert source["id"] not in hidden.text
    hidden_thread = await client.get(f"/api/pilot/planning-items/{thread_item_id}")
    assert hidden_thread.status_code == 200
    assert hidden_thread.json()["related_resource"] is None
    assert thread_id not in hidden_thread.text


async def test_calendar_date_only_timed_zones_and_dst(ui_api):
    client, _c, _ = ui_api
    all_day = await new_event(client, end_date="2026-12-04")
    assert all_day.status_code == 202, all_day.text
    event = all_day.json()["event"]
    assert event["all_day"] is True and event["date"] == "2026-12-02"
    assert event["end_date"] == "2026-12-04"
    assert event["start_at"] is None and event["time_zone"] is None

    replay = await new_event(client, end_date="2026-12-04")
    assert replay.status_code == 200 and replay.json()["event"] == event
    changed = await new_event(client, end_date="2026-12-05")
    assert changed.status_code == 409

    timed = await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "timed-1",
            "title": "Work block",
            "all_day": False,
            "start": "2026-12-02T20:00:00",
            "end": "2026-12-02T21:30:00",
            "time_zone": "America/New_York",
        },
    )
    assert timed.status_code == 202, timed.text
    timed_event = timed.json()["event"]
    assert timed_event["start_at"] == "2026-12-03T01:00:00+00:00"
    assert timed_event["end_at"] == "2026-12-03T02:30:00+00:00"
    assert timed_event["time_zone"] == "America/New_York"
    assert timed_event["date"] is None

    nonexistent = await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "dst-nonexistent",
            "title": "Gap",
            "all_day": False,
            "start": "2026-03-08T02:30:00",
            "end": "2026-03-08T03:30:00",
            "time_zone": "America/New_York",
        },
    )
    assert nonexistent.status_code == 422, nonexistent.text
    assert nonexistent.json()["field"] == "start"
    ambiguous = await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "dst-ambiguous",
            "title": "Fold",
            "all_day": False,
            "start": "2026-11-01T01:30:00",
            "end": "2026-11-01T02:30:00",
            "time_zone": "America/New_York",
        },
    )
    assert ambiguous.status_code == 422, ambiguous.text
    assert ambiguous.json()["field"] == "start"
    assert len(ambiguous.json()["offsets"]) == 2

    ny = await client.get(
        "/api/pilot/calendar?start=2026-12-01&end=2026-12-05&time_zone=America/New_York"
    )
    tokyo = await client.get(
        "/api/pilot/calendar?start=2026-12-01&end=2026-12-05&time_zone=Asia/Tokyo"
    )
    assert ny.status_code == 200 and tokyo.status_code == 200
    ny_entries = {row["id"]: row for row in ny.json()["entries"]}
    tokyo_entries = {row["id"]: row for row in tokyo.json()["entries"]}
    assert set(ny_entries) == set(tokyo_entries) == {event["id"], timed_event["id"]}
    assert ny_entries[event["id"]]["local_date"] == "2026-12-02"
    assert tokyo_entries[event["id"]]["local_date"] == "2026-12-02"
    assert ny_entries[timed_event["id"]]["local_date"] == "2026-12-02"
    assert tokyo_entries[timed_event["id"]]["local_date"] == "2026-12-03"
    assert tokyo_entries[timed_event["id"]]["start_at"] == timed_event["start_at"]


async def test_calendar_window_bounds_and_sources(ui_api):
    client, _c, _ = ui_api
    first_window = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-31")
    assert first_window.status_code == 200, first_window.text
    cap = await client.get("/api/pilot/calendar?start=2026-01-01&end=2026-03-04")
    assert cap.status_code == 422
    for query in (
        "start=2026-13-01&end=2026-12-31",
        "start=2026-12-02&end=2026-12-01",
        "start=2026-12-01&end=2026-12-02&time_zone=Mars/Olympus",
        "start=2026-12-01",
    ):
        assert (await client.get(f"/api/pilot/calendar?{query}")).status_code == 422
    body = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-02")).json()
    assert body["sources"]["scheduled_run"] == {
        "available": False,
        "reason": "no_durable_confirmed_occurrence_source",
    }
    assert body["sources"]["planned_event"]["available"] is True
    assert body["sources"]["due_date"]["available"] is True


async def test_calendar_cas_delete_and_derived_entries(ui_api):
    client, c, _ = ui_api
    created = await new_event(client)
    event = created.json()["event"]
    item = (await new_item(client, due_date="2026-12-02")).json()["item"]
    path = f"/api/pilot/calendar/events/{event['id']}"

    stale_patch = await client.patch(path, json={"version": 1, "title": "Changed"})
    assert stale_patch.status_code == 200
    assert stale_patch.json()["version"] == 2 and stale_patch.json()["title"] == "Changed"
    rejected_patch = await client.patch(path, json={"version": 1, "title": "Wrong"})
    assert rejected_patch.status_code == 409
    assert rejected_patch.json()["event"]["title"] == "Changed"
    stale_delete = await client.request("DELETE", path, json={"version": 1})
    assert stale_delete.status_code == 409 and stale_delete.json()["event"]["version"] == 2
    deleted = await client.request("DELETE", path, json={"version": 2})
    assert deleted.status_code == 200 and deleted.json() == {"deleted": True, "id": event["id"]}
    assert (await client.request("DELETE", path, json={"version": 2})).status_code == 404

    calendar = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")).json()
    due = [entry for entry in calendar["entries"] if entry["source"] == "due_date"]
    assert len(due) == 1 and due[0]["date"] == "2026-12-02"
    assert due[0]["related_resource"] == {"kind": "planning_item", "id": item["id"]}
    assert (
        await client.request(
            "DELETE", f"/api/pilot/calendar/events/{due[0]['id']}", json={"version": 1}
        )
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/pilot/calendar/events/{due[0]['id']}", json={"version": 1, "title": "x"}
        )
    ).status_code == 404
    assert c["requests"] == []


async def test_calendar_event_patch_replaces_temporal_block(ui_api):
    client, _c, _ = ui_api
    created = await new_event(client, "temporal-1")
    event = created.json()["event"]
    patched = await client.patch(
        f"/api/pilot/calendar/events/{event['id']}",
        json={
            "version": 1,
            "title": "Timed review",
            "all_day": False,
            "start": "2026-12-02T20:00:00",
            "end": "2026-12-02T21:00:00",
            "time_zone": "America/New_York",
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["all_day"] is False and body["date"] is None
    assert body["start_at"] == "2026-12-03T01:00:00+00:00"
    assert body["end_at"] == "2026-12-03T02:00:00+00:00"
    assert body["version"] == 2

    invalid_patch = await client.patch(
        f"/api/pilot/calendar/events/{event['id']}",
        json={
            "version": 2,
            "all_day": False,
            "start": "2026-03-08T02:30:00",
            "end": "2026-03-08T03:30:00",
            "time_zone": "America/New_York",
        },
    )
    assert invalid_patch.status_code == 422 and invalid_patch.json()["field"] == "start"
    listed = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-05")).json()
    updated = [entry for entry in listed["entries"] if entry["id"] == event["id"]]
    assert len(updated) == 1
    assert updated[0]["version"] == 2 and updated[0]["title"] == "Timed review"


async def test_scheduler_artifacts_never_become_confirmed_occurrences(ui_api):
    client, _c, app = ui_api
    confirmed = {
        "owner_id": "owner",
        "id": "run-1",
        "title": "Confirmed nightly run",
        "state": "confirmed",
        "kind": "scheduler_occurrence",
        "start_at": "2026-12-02T03:00:00+00:00",
        "end_at": "2026-12-02T03:30:00+00:00",
        "time_zone": "UTC",
        "version": 3,
    }
    artifact = {
        "owner_id": "owner",
        "id": "artifact-1",
        "title": "Generated cron line",
        "state": "confirmed",
        "kind": "cron_artifact",
        "generated_by": "agency.forge.scheduler.generate_schedule",
        "start_at": "2026-12-02T04:00:00+00:00",
        "end_at": "2026-12-02T04:30:00+00:00",
    }
    foreign = {**confirmed, "id": "run-2", "owner_id": "other"}
    pending = {**confirmed, "id": "run-3", "state": "queued"}
    app.state.scheduler_occurrences = lambda _principal, _start, _end: [
        confirmed,
        artifact,
        foreign,
        pending,
    ]
    body = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")).json()
    assert body["sources"]["scheduled_run"] == {
        "available": True,
        "reason": "durable_confirmed_occurrences",
    }
    runs = [entry for entry in body["entries"] if entry["source"] == "scheduled_run"]
    assert [entry["id"] for entry in runs] == ["sched-run-1"]
    assert runs[0]["version"] == 3
    assert [entry["title"] for entry in body["entries"]] == ["Confirmed nightly run"]

    app.state.scheduler_occurrences = lambda _principal, _start, _end: [artifact, foreign]
    body = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")).json()
    assert body["entries"] == []

    def broken(_principal, _start, _end):
        raise RuntimeError("source down")

    app.state.scheduler_occurrences = broken
    body = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")).json()
    assert body["sources"]["scheduled_run"]["available"] is False
    assert body["sources"]["scheduled_run"]["reason"] == "source_unavailable"

    app.state.scheduler_occurrences = lambda _principal, _start, _end: [confirmed] * 501
    body = (await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")).json()
    assert body["sources"]["scheduled_run"]["reason"] == "occurrence_source_exceeds_limit"
    assert body["entries"] == []


async def test_calendar_write_guard_semantics(ui_api):
    client, _c, _ = ui_api
    client.headers.pop("Authorization")
    assert (await client.post("/api/pilot/calendar/events", json={})).status_code == 401
    client.headers["Authorization"] = f"Bearer {OWNER_TOKEN}"
    invalid = await client.post(
        "/api/pilot/calendar/events",
        json={"request_id": "e", "title": "t", "all_day": True},
    )
    assert invalid.status_code == 422
    extra = await client.post(
        "/api/pilot/calendar/events",
        json={
            "request_id": "e",
            "title": "t",
            "all_day": True,
            "date": "2026-12-02",
            "execute": True,
        },
    )
    assert extra.status_code == 422
    span = await new_event(client, "e-span", end_date="2027-12-02")
    assert span.status_code == 422
    assert (
        await client.request("DELETE", "/api/pilot/calendar/events/missing", json={"version": 1})
    ).status_code == 404


@asynccontextmanager
async def durable_ui_api(concrete, db_path, service, *, token=OWNER_TOKEN, owner_id="owner"):
    """Boot a fresh app bound to one durable planning/calendar database."""
    auth = OwnerAuthenticator(
        owner_id=owner_id,
        subject_id=f"subject-{owner_id}",
        bearer_secret=SecretStr(token),
    )
    app = create_app(concrete["butler"], pilot=service, authenticator=auth)
    app.state.planning_calendar_db = db_path
    async with concrete["client"](
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, concrete, app


async def test_planning_and_calendar_records_survive_restart(concrete, tmp_path):
    db_path = tmp_path / "planning_calendar.sqlite3"
    service = make_service(concrete)
    await service.start()
    try:
        async with durable_ui_api(concrete, db_path, service) as (client, _c, _app):
            thread = await client.post(
                "/api/pilot/threads", json={"request_id": "thread-restart", "title": "Linked"}
            )
            assert thread.status_code == 201, thread.text
            thread_id = thread.json()["thread"]["id"]
            item_body = {
                "request_id": "plan-restart",
                "title": "Draft release notes",
                "priority": "high",
                "due_date": "2026-12-02",
                "related_resource": {"kind": "thread", "id": thread_id},
            }
            created_item = await client.post("/api/pilot/planning-items", json=item_body)
            assert created_item.status_code == 202, created_item.text
            item_id = created_item.json()["item"]["id"]
            patched_item = await client.patch(
                f"/api/pilot/planning-items/{item_id}", json={"version": 1, "status": "done"}
            )
            assert patched_item.status_code == 200, patched_item.text
            event_body = {
                "request_id": "event-restart",
                "title": "Review window",
                "all_day": True,
                "date": "2026-12-02",
            }
            created_event = await client.post("/api/pilot/calendar/events", json=event_body)
            assert created_event.status_code == 202, created_event.text
            event_id = created_event.json()["event"]["id"]
            patched_event = await client.patch(
                f"/api/pilot/calendar/events/{event_id}",
                json={"version": 1, "title": "Final review"},
            )
            assert patched_event.status_code == 200, patched_event.text
            assert db_path.exists()

        async with durable_ui_api(concrete, db_path, service) as (client, c, _app):
            restored = await client.get(f"/api/pilot/planning-items/{item_id}")
            assert restored.status_code == 200, restored.text
            assert restored.json()["status"] == "done"
            assert restored.json()["version"] == 2
            assert restored.json()["due_date"] == "2026-12-02"
            assert restored.json()["related_resource"] == {"kind": "thread", "id": thread_id}
            replay_item = await client.post("/api/pilot/planning-items", json=item_body)
            assert replay_item.status_code == 200 and replay_item.json()["replayed"] is True
            assert replay_item.json()["item"]["id"] == item_id

            calendar = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")
            assert calendar.status_code == 200, calendar.text
            events = [row for row in calendar.json()["entries"] if row["id"] == event_id]
            assert len(events) == 1
            assert events[0]["title"] == "Final review" and events[0]["version"] == 2
            replay_event = await client.post("/api/pilot/calendar/events", json=event_body)
            assert replay_event.status_code == 200 and replay_event.json()["replayed"] is True
            assert replay_event.json()["event"]["id"] == event_id
            assert c["requests"] == []
    finally:
        await service.stop()


async def test_restart_preserves_owner_scope_isolation(concrete, tmp_path):
    db_path = tmp_path / "planning_calendar.sqlite3"
    service = make_service(concrete)
    await service.start()
    try:
        async with durable_ui_api(concrete, db_path, service) as (client, _c, _app):
            item_id = (await new_item(client)).json()["item"]["id"]
            event_id = (await new_event(client)).json()["event"]["id"]

        async with durable_ui_api(
            concrete, db_path, service, token=OTHER_TOKEN, owner_id="other"
        ) as (client, _c, _app):
            assert (await client.get("/api/pilot/planning-items")).json() == {
                "items": [],
                "next_cursor": None,
            }
            assert (await client.get(f"/api/pilot/planning-items/{item_id}")).status_code == 404
            window = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")
            assert window.status_code == 200 and window.json()["entries"] == []
            other_id = (await new_item(client, "plan-other")).json()["item"]["id"]

        async with durable_ui_api(concrete, db_path, service) as (client, _c, _app):
            assert (await client.get(f"/api/pilot/planning-items/{item_id}")).status_code == 200
            assert (await client.get(f"/api/pilot/planning-items/{other_id}")).status_code == 404
            window = await client.get("/api/pilot/calendar?start=2026-12-01&end=2026-12-03")
            assert [row["id"] for row in window.json()["entries"]] == [event_id]
    finally:
        await service.stop()


def test_failed_planning_commit_preserves_the_visible_bucket(tmp_path, monkeypatch):
    from agency.prototype.planning_api import OwnerDataStore

    path = tmp_path / "planning.db"
    store = OwnerDataStore(path)
    bucket = store.bucket("owner")
    bucket.sequence = 1
    store.persist("owner")

    def unavailable():
        raise OSError("injected storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", unavailable)
        with pytest.raises(OSError, match="injected storage failure"), store.edit("owner"):
            bucket.sequence = 2
            store.persist("owner")

    assert store.bucket("owner") is bucket
    assert bucket.sequence == OwnerDataStore(path).bucket("owner").sequence == 1
