"""Tests for Batch 1 (Tasks 01-03): Discussion board contracts, schema, replay, and isolation."""

from __future__ import annotations

import concurrent.futures
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.admission.models import OwnerPrincipal, PilotError
from agency.board_scope import WorkBindingStore, WorkScope
from agency.prototype.board import (
    BOARD_SCHEMA,
    Change,
    OpenTopic,
    Reply,
    board_change_sync,
    board_create_topic_sync,
    board_get_topic_sync,
    board_list_topics_sync,
    board_reply_sync,
    board_search_saved_sync,
)
from agency.prototype.collaboration import ConversationStore


def _seed_legacy_group(
    db_path: Path, owner_id: str, thread_id: str, *, kind: str = "group"
) -> None:
    import json
    import time

    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute(
            "INSERT INTO pilot_conversation_ext(resource_id, owner_id, thread_id, resource_kind, request_id, data_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'thread', ?, ?, ?, ?)",
            (
                thread_id,
                owner_id,
                thread_id,
                f"req-{thread_id}",
                json.dumps({"kind": kind, "participant_agent_ids": ["agent-a", "agent-b"]}),
                time.time(),
                time.time(),
            ),
        )
    finally:
        conn.close()


def _seed_human_work(
    db_path: Path, realm: str, ws: str, human: str, req: str, thr: str
) -> WorkScope:
    bindings = WorkBindingStore(db_path)
    bindings.initialize()
    b, _ = bindings.admit(
        WorkScope.base(realm=realm, workspace_id=ws, human_id=human),
        request_id=req,
        thread_id=thr,
        message="initial work request",
    )
    return b.scope()


# --------------------------------------------------------------------------- #
# Task 01 — Closed inputs and safe text
# --------------------------------------------------------------------------- #


def test_reply_contract() -> None:
    assert Reply(request_id="r1", body="  found it  ").body == "found it"
    for extra in (
        {"body": " "},
        {"body": "x" * 2001},
        {"author": "admin"},
        {"kind": "approval"},
        {"request_id": "../bad"},
    ):
        with pytest.raises(ValidationError):
            Reply.model_validate({"request_id": "r1", "body": "ok"} | extra)


def test_open_topic_and_change_contracts() -> None:
    t = OpenTopic(
        request_id="req-open-1",
        work_id="work-1",
        thread_id="thr-1",
        title="  Retry duplicate order  ",
        body="  Saw two IDs  ",
    )
    assert t.title == "Retry duplicate order"
    assert t.body == "Saw two IDs"
    with pytest.raises(ValidationError):
        OpenTopic(request_id="r", work_id="w", thread_id="t", title="x" * 121, body="ok")
    with pytest.raises(ValidationError):
        OpenTopic(request_id="r", work_id="w", thread_id="t", title="   ", body="ok")

    c_accept = Change(request_id="c1", action="accept", expected_version=1, answer_seq=2)
    assert c_accept.answer_seq == 2
    with pytest.raises(ValidationError):
        Change(request_id="c2", action="accept", expected_version=1)
    with pytest.raises(ValidationError):
        Change(request_id="c3", action="reopen", expected_version=2, answer_seq=2)
    with pytest.raises(ValidationError):
        Change(request_id="c4", action="save", expected_version=0)


# --------------------------------------------------------------------------- #
# Task 02 — SQLite schema and atomic creation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_create_restart(tmp_path: Path) -> None:
    db = tmp_path / "pilot.db"
    owner = OwnerPrincipal(owner_id="owner-a", transport="local", subject_id="owner-a")

    store1 = ConversationStore(str(db))
    await store1.initialize()
    await store1.initialize()  # idempotent double init
    _seed_legacy_group(db, owner.owner_id, "grp-1", kind="group")

    cmd = OpenTopic(
        request_id="open-1",
        work_id="work-1",
        thread_id="grp-1",
        title="Why duplicate?",
        body="Bearer sk_test_secretvalue123456789012345 caused retry",
    )
    created = await store1.board_open_topic(owner, cmd)
    assert created["seq"] == 1
    assert created["version"] == 1
    topic_id = created["topic_id"]

    # Reopen with a second independent store instance.
    store2 = ConversationStore(str(db))
    await store2.initialize()
    detail = await store2.board_get_topic(owner, topic_id)
    assert detail["topic"]["id"] == topic_id
    assert detail["topic"]["version"] == 1
    assert detail["topic"]["saved"] is False
    assert detail["topic"]["answer"] is None
    assert len(detail["posts"]) == 1
    assert detail["posts"][0]["seq"] == 1
    assert detail["posts"][0]["kind"] == "question"
    # Secret redacted before storage.
    assert "sk_test_secretvalue123456789012345" not in detail["posts"][0]["body"]
    assert "[REDACTED]" in detail["posts"][0]["body"]

    # Non-group legacy thread rejected.
    _seed_legacy_group(db, owner.owner_id, "thr-butler", kind="butler")
    with pytest.raises(PilotError) as exc_info:
        await store2.board_open_topic(
            owner,
            OpenTopic(
                request_id="open-bad",
                work_id="w1",
                thread_id="thr-butler",
                title="Nope",
                body="should fail",
            ),
        )
    assert exc_info.value.code == "not_found"


# --------------------------------------------------------------------------- #
# Task 03 — Replies, replay, race, answer lifecycle, isolation
# --------------------------------------------------------------------------- #


def test_replay_and_race(tmp_path: Path) -> None:
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.executescript(BOARD_SCHEMA)
    conn.close()
    scope = _seed_human_work(db, "human", "ws-1", "alice", "req-1", "thr-1")
    owner = scope.partition

    opened = board_create_topic_sync(
        db,
        owner=owner,
        cmd=OpenTopic(
            request_id="o1", work_id=scope.work_id, thread_id=scope.thread_id, title="T", body="Q"
        ),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    tid = opened["topic_id"]

    # Two distinct concurrent replies across two connections get seq 2 and 3.
    def post(req: str, body: str) -> dict[str, object]:
        return board_reply_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Reply(request_id=req, body=body, parent_seq=1, kind="finding"),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(post, "rep-a", "finding A")
        f2 = pool.submit(post, "rep-b", "finding B")
        r1, r2 = f1.result(), f2.result()

    assert sorted([r1["seq"], r2["seq"]]) == [2, 3]

    # Exact replay yields original result with no extra post.
    replay = post("rep-a", "finding A")
    assert replay == r1
    detail = board_get_topic_sync(db, owner=owner, topic_id=tid, mode="human")
    assert len(detail["posts"]) == 3

    # Changed body, operation, or topic under same request_id conflicts.
    with pytest.raises(PilotError) as e1:
        post("rep-a", "different body")
    assert e1.value.code == "conflict"

    with pytest.raises(PilotError) as e2:
        board_change_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Change(request_id="rep-a", action="accept", expected_version=3, answer_seq=2),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )
    assert e2.value.code == "conflict"

    # Missing parent_seq fails.
    with pytest.raises(PilotError):
        board_reply_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Reply(request_id="rep-bad-parent", body="bad", parent_seq=99),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )


def test_answer_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.executescript(BOARD_SCHEMA)
    conn.close()
    scope = _seed_human_work(db, "human", "ws-1", "alice", "req-1", "thr-1")
    owner = scope.partition

    opened = board_create_topic_sync(
        db,
        owner=owner,
        cmd=OpenTopic(
            request_id="o1",
            work_id=scope.work_id,
            thread_id=scope.thread_id,
            title="Retry key",
            body="Q",
        ),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    tid = opened["topic_id"]
    rep = board_reply_sync(
        db,
        owner=owner,
        topic_id=tid,
        cmd=Reply(request_id="r2", body="Check before insert", parent_seq=1, kind="finding"),
        actor_kind="worker",
        actor_id="agent-a",
        mode="human",
        allow_internal=True,
    )
    assert rep["seq"] == 2
    assert rep["version"] == 2

    # Cannot accept question (seq 1).
    with pytest.raises(PilotError):
        board_change_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Change(request_id="c-q", action="accept", expected_version=2, answer_seq=1),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )

    # Cannot save without an accepted answer.
    with pytest.raises(PilotError):
        board_change_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Change(request_id="c-save-early", action="save", expected_version=2),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )

    # Stale expected_version conflicts.
    with pytest.raises(PilotError) as stale:
        board_change_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Change(request_id="c-stale", action="accept", expected_version=1, answer_seq=2),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )
    assert stale.value.code == "conflict"

    # Accept seq 2.
    accepted = board_change_sync(
        db,
        owner=owner,
        topic_id=tid,
        cmd=Change(request_id="c-accept", action="accept", expected_version=2, answer_seq=2),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    assert accepted["seq"] is None
    assert accepted["version"] == 3

    # Replies to resolved topic rejected.
    with pytest.raises(PilotError):
        board_reply_sync(
            db,
            owner=owner,
            topic_id=tid,
            cmd=Reply(request_id="r-closed", body="too late"),
            actor_kind="human",
            actor_id="alice",
            mode="human",
        )

    # Save accepted answer.
    saved = board_change_sync(
        db,
        owner=owner,
        topic_id=tid,
        cmd=Change(request_id="c-save", action="save", expected_version=3),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    assert saved["version"] == 4
    hits = board_search_saved_sync(db, owner=owner, thread_id=scope.thread_id, query="retry")
    assert len(hits) == 1
    assert hits[0]["topic_id"] == tid

    # Reopen clears answer and saved.
    reopened = board_change_sync(
        db,
        owner=owner,
        topic_id=tid,
        cmd=Change(request_id="c-reopen", action="reopen", expected_version=4),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    assert reopened["version"] == 5
    detail = board_get_topic_sync(db, owner=owner, topic_id=tid, mode="human")
    assert detail["topic"]["answer"] is None
    assert detail["topic"]["saved"] is False
    assert board_search_saved_sync(db, owner=owner, thread_id=scope.thread_id, query="retry") == []


def test_isolation(tmp_path: Path) -> None:
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.executescript(BOARD_SCHEMA)
    conn.close()
    alice = _seed_human_work(db, "human", "ws-1", "alice", "req-a", "thr-a")
    bob = _seed_human_work(db, "human", "ws-1", "bob", "req-b", "thr-b")

    opened = board_create_topic_sync(
        db,
        owner=alice.partition,
        cmd=OpenTopic(
            request_id="o1",
            work_id=alice.work_id,
            thread_id=alice.thread_id,
            title="Secret alpha",
            body="Marker CANARY-ALICE",
        ),
        actor_kind="human",
        actor_id="alice",
        mode="human",
    )
    tid = opened["topic_id"]

    # Bob cannot read, reply, search, or resolve Alice's topic.
    with pytest.raises(PilotError) as e_read:
        board_get_topic_sync(db, owner=bob.partition, topic_id=tid, mode="human")
    assert e_read.value.code == "not_found"

    with pytest.raises(PilotError) as e_reply:
        board_reply_sync(
            db,
            owner=bob.partition,
            topic_id=tid,
            cmd=Reply(request_id="b-rep", body="peek"),
            actor_kind="human",
            actor_id="bob",
            mode="human",
        )
    assert e_reply.value.code == "not_found"

    with pytest.raises(PilotError) as e_change:
        board_change_sync(
            db,
            owner=bob.partition,
            topic_id=tid,
            cmd=Change(request_id="b-chg", action="reopen", expected_version=1),
            actor_kind="human",
            actor_id="bob",
            mode="human",
        )
    assert e_change.value.code == "not_found"

    found = board_list_topics_sync(
        db, owner=bob.partition, state="open", q="CANARY-ALICE", mode="human"
    )
    assert found["topics"] == []
