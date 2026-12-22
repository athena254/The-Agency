"""Durable multi-user discussion board models, SQLite schema, and atomic operations.

Every topic, post, and idempotency receipt is partitioned by a server-computed
``owner`` partition key (canonical JSON ``[realm, workspace_id, human_id]`` for
human/channel scopes, or ``owner_id`` for legacy owner pilot group threads).
No global chat, no automatic memory writes, no approval/release authority.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agency.admission.models import PilotError
from agency.board_scope import request_fingerprint, verify_thread_work_sync
from agency.peers.redaction import redact_text
from agency.prototype.board_store import connect_sqlite, run_sqlite_read, run_sqlite_transaction

Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]

ActorKind = Literal["human", "owner", "butler", "worker", "system"]
PublicPostKind = Literal["reply", "finding", "question"]
AllPostKind = Literal["question", "reply", "finding", "evidence", "system"]
TopicState = Literal["open", "resolved", "saved"]
BoardMode = Literal["legacy_group", "human"]

BOARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS board_forge(
 owner TEXT NOT NULL,topic TEXT NOT NULL,target TEXT NOT NULL,job TEXT NOT NULL,
 cursor INTEGER NOT NULL DEFAULT -1, PRIMARY KEY(owner,topic,target,job));
CREATE TABLE IF NOT EXISTS board_topics(
 owner TEXT NOT NULL, id TEXT NOT NULL, thread TEXT NOT NULL, work TEXT NOT NULL, title TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1, answer INTEGER, saved INTEGER NOT NULL DEFAULT 0,
 updated TEXT NOT NULL, PRIMARY KEY(owner,id),
 CHECK(saved IN (0,1) AND (saved=0 OR answer IS NOT NULL)));
CREATE TABLE IF NOT EXISTS board_posts(
 owner TEXT NOT NULL, topic TEXT NOT NULL, seq INTEGER NOT NULL, parent INTEGER,
 kind TEXT NOT NULL, body TEXT NOT NULL, actor_kind TEXT NOT NULL, actor_id TEXT,
 requested_role TEXT, source TEXT, created TEXT NOT NULL,
 PRIMARY KEY(owner,topic,seq), UNIQUE(owner,topic,source));
CREATE TABLE IF NOT EXISTS board_receipts(
 owner TEXT NOT NULL, request TEXT NOT NULL, fingerprint TEXT NOT NULL,
 result_json TEXT NOT NULL, PRIMARY KEY(owner,request));
CREATE INDEX IF NOT EXISTS board_recent ON board_topics(owner,updated DESC,id DESC);
CREATE INDEX IF NOT EXISTS board_by_work ON board_topics(owner,work,updated DESC,id DESC);
"""


class Command(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    request_id: Id


class OpenTopic(Command):
    work_id: Id
    thread_id: Id
    title: Title
    body: Body


class Reply(Command):
    body: Body
    parent_seq: Annotated[int, Field(ge=1)] | None = None
    kind: PublicPostKind = "reply"


class Change(Command):
    action: Literal["accept", "reopen", "save", "unsave"]
    expected_version: Annotated[int, Field(ge=1)]
    answer_seq: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _validate_answer_seq(self) -> Change:
        if self.action == "accept" and self.answer_seq is None:
            raise ValueError("answer_seq is required for accept")
        if self.action != "accept" and self.answer_seq is not None:
            raise ValueError("answer_seq is only allowed for accept")
        return self


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_text(text: str, *, max_len: int) -> str:
    if len(text) > max_len:
        raise PilotError("invalid_request")
    stripped = text.strip()
    if not stripped:
        raise PilotError("invalid_request")
    return redact_text(stripped)


def _check_access_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    thread_id: str,
    work_id: str | None = None,
    mode: BoardMode,
) -> None:
    """Enforce thread/work authorization inside the active DB transaction."""
    if mode == "legacy_group":
        row = conn.execute(
            "SELECT data_json FROM pilot_conversation_ext "
            "WHERE owner_id=? AND resource_kind='thread' AND resource_id=?",
            (owner, thread_id),
        ).fetchone()
        if row is None:
            raise PilotError("not_found")
        try:
            data = json.loads(row["data_json"])
        except (ValueError, TypeError):
            raise PilotError("not_found") from None
        if not isinstance(data, dict) or data.get("kind") != "group":
            raise PilotError("not_found")
        return

    # Human / channel mode: verify durable work_bindings row in same partition.
    if work_id is not None:
        if not verify_thread_work_sync(conn, owner, thread_id, work_id):
            raise PilotError("not_found")
    else:
        row = conn.execute(
            "SELECT 1 FROM work_bindings WHERE partition=? AND thread_id=? LIMIT 1",
            (owner, thread_id),
        ).fetchone()
        if row is None:
            raise PilotError("not_found")


def _check_actor(actor_kind: str, *, allow_internal: bool) -> None:
    if actor_kind in {"system", "worker"} and not allow_internal:
        raise PilotError("forbidden")
    if actor_kind not in {"human", "owner", "butler", "worker", "system"}:
        raise PilotError("invalid_request")


def _topic_dict(row: sqlite3.Row) -> dict[str, Any]:
    answer = row["answer"]
    saved = bool(row["saved"])
    return {
        "id": str(row["id"]),
        "thread_id": str(row["thread"]),
        "work_id": str(row["work"]),
        "title": str(row["title"]),
        "version": int(row["version"]),
        "answer": int(answer) if answer is not None else None,
        "saved": saved,
        "state": "resolved" if answer is not None else "open",
        "updated_at": str(row["updated"]),
    }


def _post_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "topic_id": str(row["topic"]),
        "seq": int(row["seq"]),
        "parent_seq": int(row["parent"]) if row["parent"] is not None else None,
        "kind": str(row["kind"]),
        "body": str(row["body"]),
        "actor_kind": str(row["actor_kind"]),
        "actor_id": str(row["actor_id"]) if row["actor_id"] is not None else None,
        "requested_role": str(row["requested_role"]) if row["requested_role"] is not None else None,
        "source": str(row["source"]) if row["source"] is not None else None,
        "created_at": str(row["created"]),
    }


def _check_receipt(
    conn: sqlite3.Connection, owner: str, request_id: str, fingerprint: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT fingerprint, result_json FROM board_receipts WHERE owner=? AND request=?",
        (owner, request_id),
    ).fetchone()
    if row is None:
        return None
    if str(row["fingerprint"]) != fingerprint:
        raise PilotError("conflict")
    result: dict[str, Any] = json.loads(str(row["result_json"]))
    return result


def _store_receipt(
    conn: sqlite3.Connection,
    owner: str,
    request_id: str,
    fingerprint: str,
    result: dict[str, Any],
) -> None:
    conn.execute(
        "INSERT INTO board_receipts(owner, request, fingerprint, result_json) VALUES (?,?,?,?)",
        (owner, request_id, fingerprint, json.dumps(result, sort_keys=True, separators=(",", ":"))),
    )


def _encode_cursor(owner: str, updated: str, topic_id: str) -> str:
    raw = json.dumps(
        {"v": 1, "o": owner, "u": updated, "i": topic_id},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(owner: str, cursor: str) -> tuple[str, str]:
    if not isinstance(cursor, str) or not cursor or len(cursor) > 1024:
        raise PilotError("invalid_request")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeError):
        raise PilotError("invalid_request") from None
    if (
        type(data) is not dict
        or data.get("v") != 1
        or data.get("o") != owner
        or type(data.get("u")) is not str
        or type(data.get("i")) is not str
        or not data["u"]
        or not data["i"]
    ):
        raise PilotError("invalid_request")
    return data["u"], data["i"]


# --------------------------------------------------------------------------- #
# In-transaction operations (reused by ConversationStore and human stores)
# --------------------------------------------------------------------------- #


def open_topic_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    cmd: OpenTopic,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    requested_role: str | None = None,
    source: str | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    _check_actor(actor_kind, allow_internal=allow_internal)
    title = _sanitize_text(cmd.title, max_len=120)
    body = _sanitize_text(cmd.body, max_len=2000)
    _check_access_in_tx(conn, owner=owner, thread_id=cmd.thread_id, work_id=cmd.work_id, mode=mode)
    fp = request_fingerprint(
        "open_topic",
        f"{owner}|{cmd.thread_id}|{cmd.work_id}",
        {"title": title, "body": body},
    )
    replayed = _check_receipt(conn, owner, cmd.request_id, fp)
    if replayed is not None:
        return replayed

    topic_id = uuid4().hex
    now = _now_iso()
    conn.execute(
        "INSERT INTO board_topics(owner, id, thread, work, title, version, answer, saved, updated) "
        "VALUES (?,?,?,?,?,1,NULL,0,?)",
        (owner, topic_id, cmd.thread_id, cmd.work_id, title, now),
    )
    conn.execute(
        "INSERT INTO board_posts(owner, topic, seq, parent, kind, body, actor_kind, actor_id, requested_role, source, created) "
        "VALUES (?,?,1,NULL,'question',?,?,?,?,?,?)",
        (owner, topic_id, body, actor_kind, actor_id, requested_role, source, now),
    )
    result = {"topic_id": topic_id, "seq": 1, "version": 1}
    _store_receipt(conn, owner, cmd.request_id, fp, result)
    return result


def reply_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    topic_id: str,
    cmd: Reply,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    requested_role: str | None = None,
    source: str | None = None,
    kind_override: AllPostKind | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    _check_actor(actor_kind, allow_internal=allow_internal)
    body = _sanitize_text(cmd.body, max_len=2000)
    post_kind: str = kind_override if (kind_override is not None and allow_internal) else cmd.kind
    if post_kind not in {"question", "reply", "finding", "evidence", "system"}:
        raise PilotError("invalid_request")

    topic_row = conn.execute(
        "SELECT * FROM board_topics WHERE owner=? AND id=?", (owner, topic_id)
    ).fetchone()
    if topic_row is None:
        raise PilotError("not_found")
    _check_access_in_tx(
        conn,
        owner=owner,
        thread_id=str(topic_row["thread"]),
        work_id=str(topic_row["work"]),
        mode=mode,
    )

    fp = request_fingerprint(
        "reply",
        f"{owner}|{topic_id}",
        {"body": body, "parent_seq": cmd.parent_seq, "kind": post_kind, "source": source},
    )
    replayed = _check_receipt(conn, owner, cmd.request_id, fp)
    if replayed is not None:
        return replayed

    # Idempotent source deduplication for internal workers / Forge projections.
    if source is not None:
        existing_src = conn.execute(
            "SELECT seq FROM board_posts WHERE owner=? AND topic=? AND source=?",
            (owner, topic_id, source),
        ).fetchone()
        if existing_src is not None:
            result = {
                "topic_id": topic_id,
                "seq": int(existing_src["seq"]),
                "version": int(topic_row["version"]),
            }
            _store_receipt(conn, owner, cmd.request_id, fp, result)
            return result

    # Reject writes to resolved topics (evidence/system internal notes may still be recorded).
    if topic_row["answer"] is not None and not (
        allow_internal and post_kind in {"evidence", "system"}
    ):
        raise PilotError("conflict")

    if cmd.parent_seq is not None:
        parent_row = conn.execute(
            "SELECT 1 FROM board_posts WHERE owner=? AND topic=? AND seq=?",
            (owner, topic_id, cmd.parent_seq),
        ).fetchone()
        if parent_row is None:
            raise PilotError("not_found")

    max_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS m FROM board_posts WHERE owner=? AND topic=?",
        (owner, topic_id),
    ).fetchone()
    next_seq = int(max_row["m"]) + 1
    next_version = int(topic_row["version"]) + 1
    now = _now_iso()

    conn.execute(
        "INSERT INTO board_posts(owner, topic, seq, parent, kind, body, actor_kind, actor_id, requested_role, source, created) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            owner,
            topic_id,
            next_seq,
            cmd.parent_seq,
            post_kind,
            body,
            actor_kind,
            actor_id,
            requested_role,
            source,
            now,
        ),
    )
    conn.execute(
        "UPDATE board_topics SET version=?, updated=? WHERE owner=? AND id=?",
        (next_version, now, owner, topic_id),
    )
    result = {"topic_id": topic_id, "seq": next_seq, "version": next_version}
    _store_receipt(conn, owner, cmd.request_id, fp, result)
    return result


def change_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    topic_id: str,
    cmd: Change,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    _check_actor(actor_kind, allow_internal=allow_internal)
    topic_row = conn.execute(
        "SELECT * FROM board_topics WHERE owner=? AND id=?", (owner, topic_id)
    ).fetchone()
    if topic_row is None:
        raise PilotError("not_found")
    _check_access_in_tx(
        conn,
        owner=owner,
        thread_id=str(topic_row["thread"]),
        work_id=str(topic_row["work"]),
        mode=mode,
    )

    fp = request_fingerprint(
        "change",
        f"{owner}|{topic_id}",
        {
            "action": cmd.action,
            "expected_version": cmd.expected_version,
            "answer_seq": cmd.answer_seq,
        },
    )
    replayed = _check_receipt(conn, owner, cmd.request_id, fp)
    if replayed is not None:
        return replayed

    current_version = int(topic_row["version"])
    if cmd.expected_version != current_version:
        raise PilotError("conflict")

    answer = topic_row["answer"]
    saved = int(topic_row["saved"])
    if cmd.action == "accept":
        assert cmd.answer_seq is not None
        post = conn.execute(
            "SELECT kind FROM board_posts WHERE owner=? AND topic=? AND seq=?",
            (owner, topic_id, cmd.answer_seq),
        ).fetchone()
        if post is None:
            raise PilotError("not_found")
        if str(post["kind"]) not in {"reply", "finding"}:
            raise PilotError("conflict")
        answer = cmd.answer_seq
    elif cmd.action == "reopen":
        answer = None
        saved = 0
    elif cmd.action == "save":
        if answer is None:
            raise PilotError("conflict")
        saved = 1
    elif cmd.action == "unsave":
        saved = 0
    else:
        raise PilotError("invalid_request")

    next_version = current_version + 1
    now = _now_iso()
    conn.execute(
        "UPDATE board_topics SET version=?, answer=?, saved=?, updated=? WHERE owner=? AND id=?",
        (next_version, answer, saved, now, owner, topic_id),
    )
    result = {"topic_id": topic_id, "seq": None, "version": next_version}
    _store_receipt(conn, owner, cmd.request_id, fp, result)
    return result


def get_topic_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    topic_id: str,
    after: int = 0,
    limit: int = 50,
    mode: BoardMode = "human",
) -> dict[str, Any]:
    if after < 0 or not 1 <= limit <= 50:
        raise PilotError("invalid_request")
    topic_row = conn.execute(
        "SELECT * FROM board_topics WHERE owner=? AND id=?", (owner, topic_id)
    ).fetchone()
    if topic_row is None:
        raise PilotError("not_found")
    _check_access_in_tx(
        conn,
        owner=owner,
        thread_id=str(topic_row["thread"]),
        work_id=str(topic_row["work"]),
        mode=mode,
    )
    post_rows = conn.execute(
        "SELECT * FROM board_posts WHERE owner=? AND topic=? AND seq>? ORDER BY seq ASC LIMIT ?",
        (owner, topic_id, after, limit + 1),
    ).fetchall()
    page = post_rows[:limit]
    has_more = len(post_rows) > limit
    posts = [_post_dict(row) for row in page]
    next_after = posts[-1]["seq"] if has_more and posts else None

    topic = _topic_dict(topic_row)
    answer_post = None
    if topic["answer"] is not None:
        ans_row = conn.execute(
            "SELECT * FROM board_posts WHERE owner=? AND topic=? AND seq=?",
            (owner, topic_id, topic["answer"]),
        ).fetchone()
        if ans_row is not None:
            answer_post = _post_dict(ans_row)

    return {
        "topic": topic,
        "answer_post": answer_post,
        "posts": posts,
        "next_after": next_after,
    }


def list_topics_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    state: TopicState | None = None,
    work_id: str | None = None,
    thread_id: str | None = None,
    q: str | None = None,
    limit: int = 25,
    cursor: str | None = None,
    authorize: Any = None,
    mode: BoardMode = "human",
) -> dict[str, Any]:
    if not 1 <= limit <= 50:
        raise PilotError("invalid_request")
    search = ""
    if q is not None:
        if type(q) is not str or len(q) > 100:
            raise PilotError("invalid_request")
        search = redact_text(q.strip())

    clauses = ["t.owner = ?"]
    params: list[Any] = [owner]
    if state == "open":
        clauses.append("t.answer IS NULL")
    elif state == "resolved":
        clauses.append("t.answer IS NOT NULL")
    elif state == "saved":
        clauses.append("t.saved = 1 AND t.answer IS NOT NULL")
    elif state is not None:
        raise PilotError("invalid_request")

    if work_id is not None:
        clauses.append("t.work = ?")
        params.append(work_id)
    if thread_id is not None:
        clauses.append("t.thread = ?")
        params.append(thread_id)
    if search:
        clauses.append(
            "(instr(lower(t.title), lower(?)) > 0 OR EXISTS ("
            "SELECT 1 FROM board_posts p WHERE p.owner=t.owner AND p.topic=t.id "
            "AND instr(lower(p.body), lower(?)) > 0))"
        )
        params.extend([search, search])
    if cursor is not None:
        cur_updated, cur_id = _decode_cursor(owner, cursor)
        clauses.append("(t.updated < ? OR (t.updated = ? AND t.id < ?))")
        params.extend([cur_updated, cur_updated, cur_id])

    # Rank in SQL, then authorize in Python: limit+1 rows is exactly enough to
    # decide has_more, so the scan and its per-row authorization stay bounded.
    sql = (
        f"SELECT t.*, "
        f"(SELECT COUNT(*) FROM board_posts p WHERE p.owner=t.owner AND p.topic=t.id) AS post_count, "
        f"(SELECT MAX(0, COUNT(*) - 1) FROM board_posts p WHERE p.owner=t.owner AND p.topic=t.id) AS reply_count "
        f"FROM board_topics t WHERE {' AND '.join(clauses)} "
        f"ORDER BY t.updated DESC, t.id DESC LIMIT ?"
    )
    rows = conn.execute(sql, [*params, limit + 1])

    visible: list[dict[str, Any]] = []
    for row in rows:
        if len(visible) > limit:
            break
        try:
            if authorize:
                authorize(str(row["thread"]))
            _check_access_in_tx(
                conn,
                owner=owner,
                thread_id=str(row["thread"]),
                work_id=str(row["work"]),
                mode=mode,
            )
        except PilotError:
            continue
        item = _topic_dict(row)
        item["post_count"] = int(row["post_count"])
        item["reply_count"] = int(row["reply_count"])
        visible.append(item)

    has_more = len(visible) > limit
    page = visible[:limit]
    next_cursor = (
        _encode_cursor(owner, page[-1]["updated_at"], page[-1]["id"]) if has_more and page else None
    )
    return {"topics": page, "next_cursor": next_cursor}


def search_saved_in_tx(
    conn: sqlite3.Connection,
    *,
    owner: str,
    thread_id: str | None = None,
    query: str,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Find saved accepted answers matching normalized tokens within the same partition/thread."""
    if not 1 <= limit <= 10:
        raise PilotError("invalid_request")
    safe_q = redact_text(query.strip())
    tokens = [
        tok
        for tok in "".join(ch if ch.isalnum() else " " for ch in safe_q.lower()).split()
        if len(tok) >= 2
    ]
    if not tokens:
        return []
    if thread_id is not None:
        rows = conn.execute(
            "SELECT t.*, p.body AS answer_body, p.actor_kind AS answer_actor_kind, "
            "p.actor_id AS answer_actor_id, p.created AS answer_created "
            "FROM board_topics t JOIN board_posts p "
            "ON p.owner=t.owner AND p.topic=t.id AND p.seq=t.answer "
            "WHERE t.owner=? AND t.thread=? AND t.saved=1 AND t.answer IS NOT NULL "
            "ORDER BY t.updated DESC, t.id DESC",
            (owner, thread_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT t.*, p.body AS answer_body, p.actor_kind AS answer_actor_kind, "
            "p.actor_id AS answer_actor_id, p.created AS answer_created "
            "FROM board_topics t JOIN board_posts p "
            "ON p.owner=t.owner AND p.topic=t.id AND p.seq=t.answer "
            "WHERE t.owner=? AND t.saved=1 AND t.answer IS NOT NULL "
            "ORDER BY t.updated DESC, t.id DESC",
            (owner,),
        ).fetchall()
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for row in rows:
        title_lower = str(row["title"]).lower()
        score = sum(1 for tok in set(tokens) if tok in title_lower)
        if score <= 0:
            continue
        scored.append(
            (
                score,
                str(row["updated"]),
                {
                    "topic_id": str(row["id"]),
                    "thread_id": str(row["thread"]),
                    "work_id": str(row["work"]),
                    "title": str(row["title"]),
                    "answer_seq": int(row["answer"]),
                    "body": str(row["answer_body"])[:500],
                    "actor_kind": str(row["answer_actor_kind"]),
                    "actor_id": str(row["answer_actor_id"])
                    if row["answer_actor_id"] is not None
                    else None,
                    "updated_at": str(row["updated"]),
                    "score": score,
                },
            )
        )
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:limit]]


# --------------------------------------------------------------------------- #
# Synchronous convenience wrappers (isolated DB handles)
# --------------------------------------------------------------------------- #


def ensure_board_schema(db_path: str | Path) -> None:
    conn = connect_sqlite(db_path)
    try:
        conn.executescript(BOARD_SCHEMA)
    finally:
        conn.close()


def board_create_topic_sync(
    db_path: str | Path,
    *,
    owner: str,
    cmd: OpenTopic,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    requested_role: str | None = None,
    source: str | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    return run_sqlite_transaction(
        db_path,
        lambda conn: open_topic_in_tx(
            conn,
            owner=owner,
            cmd=cmd,
            actor_kind=actor_kind,
            actor_id=actor_id,
            requested_role=requested_role,
            source=source,
            mode=mode,
            allow_internal=allow_internal,
        ),
    )


def board_reply_sync(
    db_path: str | Path,
    *,
    owner: str,
    topic_id: str,
    cmd: Reply,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    requested_role: str | None = None,
    source: str | None = None,
    kind_override: AllPostKind | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    return run_sqlite_transaction(
        db_path,
        lambda conn: reply_in_tx(
            conn,
            owner=owner,
            topic_id=topic_id,
            cmd=cmd,
            actor_kind=actor_kind,
            actor_id=actor_id,
            requested_role=requested_role,
            source=source,
            kind_override=kind_override,
            mode=mode,
            allow_internal=allow_internal,
        ),
    )


def board_change_sync(
    db_path: str | Path,
    *,
    owner: str,
    topic_id: str,
    cmd: Change,
    actor_kind: ActorKind,
    actor_id: str | None = None,
    mode: BoardMode = "human",
    allow_internal: bool = False,
) -> dict[str, Any]:
    return run_sqlite_transaction(
        db_path,
        lambda conn: change_in_tx(
            conn,
            owner=owner,
            topic_id=topic_id,
            cmd=cmd,
            actor_kind=actor_kind,
            actor_id=actor_id,
            mode=mode,
            allow_internal=allow_internal,
        ),
    )


def board_get_topic_sync(
    db_path: str | Path,
    *,
    owner: str,
    topic_id: str,
    after: int = 0,
    limit: int = 50,
    mode: BoardMode = "human",
) -> dict[str, Any]:
    return run_sqlite_read(
        db_path,
        lambda conn: get_topic_in_tx(
            conn, owner=owner, topic_id=topic_id, after=after, limit=limit, mode=mode
        ),
    )


def board_list_topics_sync(
    db_path: str | Path,
    *,
    owner: str,
    state: TopicState | None = None,
    work_id: str | None = None,
    thread_id: str | None = None,
    q: str | None = None,
    limit: int = 25,
    cursor: str | None = None,
    mode: BoardMode = "human",
) -> dict[str, Any]:
    return run_sqlite_read(
        db_path,
        lambda conn: list_topics_in_tx(
            conn,
            owner=owner,
            state=state,
            work_id=work_id,
            thread_id=thread_id,
            q=q,
            limit=limit,
            cursor=cursor,
            mode=mode,
        ),
    )


def board_search_saved_sync(
    db_path: str | Path,
    *,
    owner: str,
    thread_id: str | None = None,
    query: str,
    limit: int = 2,
) -> list[dict[str, Any]]:
    return run_sqlite_read(
        db_path,
        lambda conn: search_saved_in_tx(
            conn, owner=owner, thread_id=thread_id, query=query, limit=limit
        ),
    )


__all__ = [
    "BOARD_SCHEMA",
    "ActorKind",
    "AllPostKind",
    "BoardMode",
    "Body",
    "Change",
    "Command",
    "Id",
    "OpenTopic",
    "PublicPostKind",
    "Reply",
    "Title",
    "TopicState",
    "board_change_sync",
    "board_create_topic_sync",
    "board_get_topic_sync",
    "board_list_topics_sync",
    "board_reply_sync",
    "board_search_saved_sync",
    "change_in_tx",
    "ensure_board_schema",
    "get_topic_in_tx",
    "list_topics_in_tx",
    "open_topic_in_tx",
    "reply_in_tx",
    "search_saved_in_tx",
]
