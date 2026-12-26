"""Tests for Batch 1 (Tasks 01-03): Discussion board contracts, schema, replay, and isolation."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import threading
import time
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
    ensure_board_schema,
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


# --------------------------------------------------------------------------- #
# Hardening slice - board read path and SQLite durability
# --------------------------------------------------------------------------- #


def test_connection_pins_durability_pragmas(tmp_path: Path) -> None:
    """Every connection pins WAL, full sync, and foreign keys instead of assuming them."""
    from agency.prototype.board_store import connect_sqlite

    conn = connect_sqlite(tmp_path / "fresh.db")
    try:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2  # FULL
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
    finally:
        conn.close()


def test_read_transaction_does_not_block_writer(tmp_path: Path) -> None:
    """A board read holds a snapshot, not the write lock: a concurrent write proceeds."""
    from agency.prototype.board_store import run_sqlite_read, run_sqlite_transaction

    db = tmp_path / "board.db"
    ensure_board_schema(db)

    def insert(request: str):
        return lambda conn: conn.execute(
            "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
            "VALUES ('owner', ?, 'fp', '{}')",
            (request,),
        )

    run_sqlite_transaction(db, insert("r1"))

    read_started = threading.Event()
    release_read = threading.Event()
    seen: dict[str, object] = {}

    def reader() -> None:
        def work(conn: sqlite3.Connection) -> tuple[int, int]:
            first = int(conn.execute("SELECT COUNT(*) FROM board_receipts").fetchone()[0])
            read_started.set()
            release_read.wait(5)
            second = int(conn.execute("SELECT COUNT(*) FROM board_receipts").fetchone()[0])
            return first, second

        try:
            seen["counts"] = run_sqlite_read(db, work)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertions below
            seen["error"] = exc

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        assert read_started.wait(5)
        # A writer with a short busy timeout must not be blocked by the open read.
        run_sqlite_transaction(db, insert("r2"), timeout=0.5)
    finally:
        release_read.set()
        thread.join(5)

    assert "error" not in seen, seen.get("error")
    assert seen["counts"] == (1, 1)  # one consistent snapshot for the whole read
    assert (
        run_sqlite_transaction(
            db, lambda conn: int(conn.execute("SELECT COUNT(*) FROM board_receipts").fetchone()[0])
        )
        == 2
    )


@pytest.mark.asyncio
async def test_board_read_wrapper_does_not_block_writer(tmp_path: Path, monkeypatch) -> None:
    """A board read wrapper holds a snapshot, not the write lock: a writer proceeds.

    The read is held open inside its transaction while a writer with a short busy
    timeout commits. If the read took ``BEGIN IMMEDIATE`` the writer would starve;
    if the read ran without a transaction the late SELECT would see the new row.
    """
    import asyncio

    from agency.prototype import board as board_module
    from agency.prototype.board_store import run_sqlite_transaction

    db = tmp_path / "pilot.db"
    owner = OwnerPrincipal(owner_id="owner-a", transport="local", subject_id="owner-a")
    store = ConversationStore(str(db))
    await store.initialize()
    _seed_legacy_group(db, owner.owner_id, "grp-1")
    created = await store.board_open_topic(
        owner,
        OpenTopic(request_id="open-1", work_id="work-1", thread_id="grp-1", title="T", body="Q"),
    )
    topic_id = created["topic_id"]

    real_get = board_module.get_topic_in_tx
    read_started = threading.Event()
    release_read = threading.Event()
    snapshot: dict[str, int] = {}

    def holding_get(conn, **kwargs):
        result = real_get(conn, **kwargs)
        read_started.set()
        release_read.wait(5)
        # Same transaction, after the writer committed: still the old snapshot.
        snapshot["posts"] = int(conn.execute("SELECT COUNT(*) FROM board_posts").fetchone()[0])
        return result

    monkeypatch.setattr(board_module, "get_topic_in_tx", holding_get)

    outcome: dict[str, object] = {}

    def reader() -> None:
        try:
            outcome["detail"] = asyncio.run(store.board_get_topic(owner, topic_id))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertions below
            outcome["error"] = exc

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        assert read_started.wait(5)
        # A writer with a short busy timeout must not be blocked by the open read.
        run_sqlite_transaction(
            db,
            lambda conn: conn.execute(
                "INSERT INTO board_posts(owner, topic, seq, parent, kind, body, actor_kind, created) "
                "VALUES (?,?,2,1,'reply','concurrent','owner','2026-01-01T00:00:00+00:00')",
                (owner.owner_id, topic_id),
            ),
            timeout=0.5,
        )
    finally:
        release_read.set()
        thread.join(10)

    assert "error" not in outcome, outcome.get("error")
    detail = outcome["detail"]
    assert isinstance(detail, dict)
    assert detail["topic"]["id"] == topic_id
    assert snapshot["posts"] == 1  # one consistent snapshot: the concurrent post is invisible


def test_list_topics_scan_is_bounded_by_page(tmp_path: Path) -> None:
    """list_topics walks at most limit+1 ranked rows instead of the whole partition."""
    from agency.prototype.board import list_topics_in_tx
    from agency.prototype.board_store import connect_sqlite

    db = tmp_path / "board.db"
    ensure_board_schema(db)
    scope = _seed_human_work(db, "human", "ws-1", "alice", "req-1", "thr-1")
    owner = scope.partition
    visible = [
        board_create_topic_sync(
            db,
            owner=owner,
            cmd=OpenTopic(
                request_id=f"o{i}",
                work_id=scope.work_id,
                thread_id=scope.thread_id,
                title=f"Visible {i}",
                body="Q",
            ),
            actor_kind="human",
            mode="human",
        )["topic_id"]
        for i in range(2)
    ]
    # Orphaned topics in the same partition (no work binding) rank after the
    # visible ones; authorization skips them, but they must not be scanned.
    conn = connect_sqlite(db)
    try:
        for i in range(30):
            conn.execute(
                "INSERT INTO board_topics(owner, id, thread, work, title, version, answer, "
                "saved, updated) VALUES (?,?,?,?,?,1,NULL,0,?)",
                (
                    owner,
                    f"hidden-{i:02d}",
                    "thr-orphan",
                    scope.work_id,
                    "Hidden",
                    f"2000-01-01T00:00:{i:02d}+00:00",
                ),
            )
    finally:
        conn.close()

    calls: list[str] = []
    conn = connect_sqlite(db)
    try:
        result = list_topics_in_tx(conn, owner=owner, limit=2, authorize=calls.append)
    finally:
        conn.close()

    assert {t["id"] for t in result["topics"]} == set(visible)
    assert len(result["topics"]) == 2
    assert len(calls) <= 2 + 1


def test_transient_write_lock_is_retried(tmp_path: Path) -> None:
    """A short-lived external write lock is retried; other errors are not."""
    from agency.prototype.board_store import connect_sqlite, run_sqlite_transaction

    db = tmp_path / "board.db"
    ensure_board_schema(db)

    def insert(request: str):
        return lambda conn: conn.execute(
            "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
            "VALUES ('owner', ?, 'fp', '{}')",
            (request,),
        )

    holder = connect_sqlite(db)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute(
        "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
        "VALUES ('owner', 'held', 'fp', '{}')"
    )
    outcome: dict[str, object] = {}
    started = threading.Event()

    def attempt() -> None:
        started.set()
        try:
            run_sqlite_transaction(db, insert("mine"), timeout=0.02)
            outcome["ok"] = True
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            outcome["error"] = exc

    thread = threading.Thread(target=attempt)
    thread.start()
    assert started.wait(5)
    # Hold the write lock past one short busy timeout (20ms) but inside the
    # bounded retry window (4 attempts x (20ms busy + 50ms pause) ~= 230ms):
    # a single attempt gives up first, the bounded retry must still succeed.
    time.sleep(0.1)
    holder.execute("ROLLBACK")
    holder.close()
    thread.join(10)
    assert outcome.get("ok") is True, outcome.get("error")

    conn = connect_sqlite(db)
    try:
        requests = {
            str(row["request"]) for row in conn.execute("SELECT request FROM board_receipts")
        }
    finally:
        conn.close()
    assert requests == {"mine"}  # the retried write committed, the held one rolled back

    # Retries are bounded: an unrelenting lock still ends in the store error.
    holder = connect_sqlite(db)
    holder.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    try:
        with pytest.raises(PilotError) as excinfo:
            run_sqlite_transaction(db, lambda conn: None, timeout=0.02)
        assert excinfo.value.code == "store"
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert time.monotonic() - started < 5

    # Non-busy SQLite errors are mapped, never retried.
    calls: list[int] = []

    def broken(conn: sqlite3.Connection) -> None:
        calls.append(1)
        conn.execute("SELECT * FROM table_that_does_not_exist")

    with pytest.raises(PilotError) as excinfo:
        run_sqlite_transaction(db, broken, timeout=0.02)
    assert excinfo.value.code == "store"
    assert len(calls) == 1


class _CommitFaultConnection:
    """Real SQLite connection proxy that fails COMMIT on demand.

    Under the mandatory WAL mode a held reader lock cannot make COMMIT busy
    (readers never block a committing writer), so the busy is injected at the
    one statement that needs it while every other call stays real.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        failures: int | None,
        message: str = "database is locked",
        errorcode: int = sqlite3.SQLITE_BUSY,
    ) -> None:
        self._conn = conn
        self._failures = failures
        self._message = message
        self._errorcode = errorcode
        self.commit_attempts = 0

    def execute(self, sql: str, *args):
        if sql.strip().upper() == "COMMIT":
            self.commit_attempts += 1
            if self._failures is None or self.commit_attempts <= self._failures:
                exc = sqlite3.OperationalError(self._message)
                exc.sqlite_errorcode = self._errorcode
                raise exc
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _install_commit_fault(
    monkeypatch,
    *,
    failures: int | None,
    message: str = "database is locked",
    errorcode: int = sqlite3.SQLITE_BUSY,
) -> list[_CommitFaultConnection]:
    from agency.prototype import board_store

    real_connect = board_store.connect_sqlite
    proxies: list[_CommitFaultConnection] = []

    def connect_with_fault(db_path, **kwargs):
        proxy = _CommitFaultConnection(
            real_connect(db_path, **kwargs),
            failures=failures,
            message=message,
            errorcode=errorcode,
        )
        proxies.append(proxy)
        return proxy

    monkeypatch.setattr(board_store, "connect_sqlite", connect_with_fault)
    return proxies


def test_busy_commit_is_retried_and_commits_once(tmp_path: Path, monkeypatch) -> None:
    """A busy COMMIT is retried in place; the work function is never re-run."""
    from agency.prototype import board_store

    db = tmp_path / "board.db"
    ensure_board_schema(db)
    proxies = _install_commit_fault(monkeypatch, failures=1)
    calls: list[int] = []

    def work(conn: sqlite3.Connection) -> None:
        calls.append(1)
        conn.execute(
            "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
            "VALUES ('owner', 'r1', 'fp', '{}')"
        )

    board_store.run_sqlite_transaction(db, work, timeout=0.05)

    assert calls == [1]
    assert proxies[-1].commit_attempts == 2  # busy COMMIT retried once, then committed
    verify = sqlite3.connect(str(db))
    try:
        assert verify.execute("SELECT COUNT(*) FROM board_receipts").fetchone()[0] == 1
    finally:
        verify.close()


def test_busy_commit_exhaustion_rolls_back_and_maps_to_store(tmp_path: Path, monkeypatch) -> None:
    """Retries stay bounded: an unrelenting busy COMMIT rolls back and maps to store."""
    from agency.prototype import board_store

    db = tmp_path / "board.db"
    ensure_board_schema(db)
    proxies = _install_commit_fault(monkeypatch, failures=None)
    calls: list[int] = []

    def work(conn: sqlite3.Connection) -> None:
        calls.append(1)
        conn.execute(
            "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
            "VALUES ('owner', 'r2', 'fp', '{}')"
        )

    with pytest.raises(PilotError) as excinfo:
        board_store.run_sqlite_transaction(db, work, timeout=0.02)
    assert excinfo.value.code == "store"
    assert calls == [1]
    assert proxies[-1].commit_attempts == 4  # first attempt + three bounded retries
    verify = sqlite3.connect(str(db))
    try:
        assert verify.execute("SELECT COUNT(*) FROM board_receipts").fetchone()[0] == 0
    finally:
        verify.close()


def test_non_busy_commit_error_is_not_retried(tmp_path: Path, monkeypatch) -> None:
    """A real COMMIT error is mapped to store on the first attempt, never retried."""
    from agency.prototype import board_store

    db = tmp_path / "board.db"
    ensure_board_schema(db)
    proxies = _install_commit_fault(
        monkeypatch, failures=None, message="disk I/O error", errorcode=sqlite3.SQLITE_IOERR
    )

    def work(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO board_receipts(owner, request, fingerprint, result_json) "
            "VALUES ('owner', 'r3', 'fp', '{}')"
        )

    with pytest.raises(PilotError) as excinfo:
        board_store.run_sqlite_transaction(db, work, timeout=0.02)
    assert excinfo.value.code == "store"
    assert proxies[-1].commit_attempts == 1
