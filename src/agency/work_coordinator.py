"""Acyclic fan-out / join coordinator layered over ``WorkQueue`` (Task 10c).

Persists parent waiting state without holding worker slots, queues only ready
nodes, rejects cyclic dependencies, propagates failures as partial evidence,
and wakes joins exactly once via a unique ``(partition, work_id, stage)`` receipt.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from agency.admission.models import PilotError
from agency.board_scope import WorkScope, request_fingerprint
from agency.prototype.board_store import connect_sqlite, run_sqlite_transaction
from agency.work_page import page_requested
from agency.work_queue import ClaimedAssignment, WorkAssignment, WorkQueue

COORDINATOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS wc_dags (
    partition   TEXT NOT NULL,
    dag_id      TEXT NOT NULL,
    request_id  TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    work_id     TEXT NOT NULL,
    thread_id   TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'running',
    deadline    TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (partition, dag_id),
    UNIQUE (partition, request_id)
);
CREATE TABLE IF NOT EXISTS wc_nodes (
    partition         TEXT NOT NULL,
    dag_id            TEXT NOT NULL,
    node_id           TEXT NOT NULL,
    task_id           TEXT NOT NULL,
    agent_id          TEXT NOT NULL,
    goal              TEXT NOT NULL,
    depends_on_json   TEXT NOT NULL DEFAULT '[]',
    state             TEXT NOT NULL DEFAULT 'waiting',
    finding           TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    PRIMARY KEY (partition, dag_id, node_id)
);
CREATE TABLE IF NOT EXISTS wc_projection(partition TEXT,dag_id TEXT,version INTEGER,
    PRIMARY KEY(partition,dag_id));
CREATE TRIGGER IF NOT EXISTS wc_team_insert AFTER INSERT ON wc_nodes WHEN NEW.node_id LIKE 'team.%'
BEGIN
    INSERT INTO wc_projection VALUES(NEW.partition,NEW.dag_id,1)
    ON CONFLICT(partition,dag_id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER IF NOT EXISTS wc_team_update AFTER UPDATE ON wc_nodes WHEN NEW.node_id LIKE 'team.%'
BEGIN
    INSERT INTO wc_projection VALUES(NEW.partition,NEW.dag_id,1)
    ON CONFLICT(partition,dag_id) DO UPDATE SET version=version+1;
END;
CREATE TABLE IF NOT EXISTS wc_sessions(dag_id TEXT PRIMARY KEY,session_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wc_options(task_id TEXT PRIMARY KEY, options TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wc_join_receipts (
    partition TEXT NOT NULL,
    work_id   TEXT NOT NULL,
    stage     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (partition, work_id, stage)
);
"""

RequestClass = Literal["direct_answer", "retrieval", "admitted_work"]

_STATUS_RE = re.compile(
    r"\b(did my|status of|is my|what happened|progress|check my|retry work|(?:my|our|track|check) order|order (?:status|number|id)|order(?=\s*#)|^order$)\b",
    re.IGNORECASE,
)
_WORK_RE = re.compile(
    r"\b(investigate|analyze|compare|refactor|implement|build|audit|review|diagnose|debug|fix|coordinate|design)\b",
    re.IGNORECASE,
)


def classify_request(message: str) -> RequestClass:
    """Classify an incoming user message without spawning speculative work."""
    text = (message or "").strip()
    if not text:
        return "direct_answer"
    if (
        page_requested(text)
        or _WORK_RE.search(text)
        or re.match(
            r"^(?:please\s+)?(?:write|draft|prepare|summarize|summarise|research|plan|evaluate)\b",
            text,
            re.IGNORECASE,
        )
    ):
        return "admitted_work"
    if _STATUS_RE.search(text):
        return "retrieval"
    return "direct_answer"


@dataclass(frozen=True)
class WorkNode:
    node_id: str
    agent_id: str
    goal: str
    depends_on: tuple[str, ...] = ()
    provider_pool: str = "default"
    cost_reservation: float = 0.0
    requires_forge_sandbox: bool = False
    priority: int = 0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _validate_dag(nodes: Sequence[WorkNode]) -> None:
    if not nodes or len(nodes) > 64:
        raise PilotError("invalid_request")
    ids = [n.node_id for n in nodes]
    if len(ids) != len(set(ids)):
        raise PilotError("invalid_request")
    id_set = set(ids)
    graph: dict[str, tuple[str, ...]] = {}
    for node in nodes:
        if not node.node_id.strip() or not node.agent_id.strip() or not node.goal.strip():
            raise PilotError("invalid_request")
        for dep in node.depends_on:
            if dep not in id_set or dep == node.node_id:
                raise PilotError("invalid_request")
        graph[node.node_id] = node.depends_on

    # Cycle detection (3-color DFS).
    color: dict[str, int] = {}

    def visit(nid: str) -> None:
        state = color.get(nid, 0)
        if state == 1:
            raise PilotError("invalid_request")
        if state == 2:
            return
        color[nid] = 1
        for dep in graph[nid]:
            visit(dep)
        color[nid] = 2

    for nid in ids:
        visit(nid)


def team_blocker(nodes: Mapping[str, Any]) -> dict[str, Any] | None:
    """Report a failed task before any downstream tasks it blocked."""
    for state in ("failed", "blocked", "cancelled"):
        for node_id in sorted(nodes):
            node = nodes[node_id]
            if node["state"] == state:
                return {"node_id": node_id, "state": state, "finding": node["finding"]}
    return None


class WorkCoordinator:
    """Schedules DAG nodes onto ``WorkQueue`` as their dependencies settle."""

    def __init__(self, queue: WorkQueue) -> None:
        self._queue = queue
        self._db_path = queue.db_path

    def initialize(self) -> None:
        conn = connect_sqlite(self._db_path)
        try:
            conn.executescript(COORDINATOR_SCHEMA)
        except sqlite3.Error:
            raise PilotError("store") from None
        finally:
            conn.close()

    def submit_dag(
        self,
        scope: WorkScope,
        *,
        request_id: str,
        nodes: Sequence[WorkNode],
        deadline_iso: str | None = None,
        session_id: str | None = None,
    ) -> tuple[str, bool]:
        _validate_dag(nodes)
        part = scope.partition
        fp = request_fingerprint(
            "submit_dag",
            f"{part}|{scope.work_id}",
            [scope.thread_id, deadline_iso, *[asdict(n) for n in nodes]],
        )
        if deadline_iso:
            try:
                deadline = datetime.fromisoformat(deadline_iso)
                if deadline.tzinfo is None or deadline <= datetime.now(UTC):
                    raise ValueError
                deadline_iso = deadline.astimezone(UTC).isoformat()
            except ValueError:
                raise PilotError("invalid_request") from None

        def work(conn: sqlite3.Connection) -> tuple[str, bool, list[WorkAssignment]]:
            existing = conn.execute(
                "SELECT dag_id, fingerprint FROM wc_dags WHERE partition=? AND request_id=?",
                (part, request_id),
            ).fetchone()
            if existing is not None:
                if str(existing["fingerprint"]) != fp:
                    raise PilotError("conflict")
                return str(existing["dag_id"]), True, []

            dag_id = uuid4().hex
            now_iso = _now_iso()
            conn.execute(
                "INSERT INTO wc_dags(partition, dag_id, request_id, fingerprint, work_id, thread_id, state, deadline, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,'running',?,?,?)",
                (
                    part,
                    dag_id,
                    request_id,
                    fp,
                    scope.work_id,
                    scope.thread_id,
                    deadline_iso,
                    now_iso,
                    now_iso,
                ),
            )
            to_enqueue: list[WorkAssignment] = []
            for node in nodes:
                task_id = f"{dag_id}:{node.node_id}"
                ready = len(node.depends_on) == 0
                conn.execute(
                    "INSERT INTO wc_nodes(partition, dag_id, node_id, task_id, agent_id, goal, depends_on_json, state, finding, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,NULL,?,?)",
                    (
                        part,
                        dag_id,
                        node.node_id,
                        task_id,
                        node.agent_id,
                        node.goal,
                        json.dumps(list(node.depends_on)),
                        "queued" if ready else "waiting",
                        now_iso,
                        now_iso,
                    ),
                )
                conn.execute(
                    "INSERT INTO wc_options VALUES (?,?)",
                    (
                        task_id,
                        json.dumps(
                            {
                                k: v
                                for k, v in asdict(node).items()
                                if k
                                in (
                                    "provider_pool",
                                    "cost_reservation",
                                    "priority",
                                    "requires_forge_sandbox",
                                )
                            }
                        ),
                    ),
                )
                if ready:
                    to_enqueue.append(
                        WorkAssignment(
                            task_id=task_id,
                            scope=scope,
                            agent_id=node.agent_id,
                            provider_pool=node.provider_pool,
                            cost_reservation=node.cost_reservation,
                            requires_forge_sandbox=node.requires_forge_sandbox,
                            dependencies=node.depends_on,
                            payload={
                                "dag_id": dag_id,
                                "node_id": node.node_id,
                                "goal": node.goal,
                                "dependency_findings": {},
                            },
                            priority=node.priority,
                        )
                    )
            if session_id:
                conn.execute("INSERT INTO wc_sessions VALUES (?,?)", (dag_id, session_id))
                if not conn.execute(
                    "UPDATE work_bindings SET task_id=?,state='running',updated_at=? WHERE partition=? AND work_id=? AND thread_id=? AND request_id=? AND operation='admit' AND task_id IS NULL",
                    (dag_id, now_iso, part, scope.work_id, scope.thread_id, request_id),
                ).rowcount:
                    raise PilotError("conflict")
            for item in to_enqueue:
                self._queue._enqueue_in_tx(conn, item, now_iso)
            return dag_id, False, []

        dag_id, replayed, _ = run_sqlite_transaction(self._db_path, work)
        return dag_id, replayed

    @staticmethod
    def _prepare_revision(
        conn: sqlite3.Connection, claimed: ClaimedAssignment, feedback: str, now: str
    ) -> dict[str, str] | None:
        """Reopen just the two free stages, retaining both original lease receipts."""
        dag = claimed.payload["dag_id"]
        part = claimed.scope.partition
        if claimed.task_id != f"{dag}:team.verify" or claimed.cost_reservation:
            return None
        writer = conn.execute(
            """SELECT n.task_id,n.node_id,n.finding FROM wc_nodes n
               JOIN wq_assignments a ON a.task_id=n.task_id AND a.partition=n.partition
               WHERE n.partition=? AND n.dag_id=? AND n.node_id IN ('team.synthesis','team.page')
               AND n.state='completed' AND a.cost_reservation=0 AND a.status='completed'""",
            (part, dag),
        ).fetchone()
        if not writer or writer["node_id"] not in claimed.dependencies:
            return None
        if (
            claimed.payload["dependency_findings"][writer["node_id"]]["finding"]
            != writer["finding"]
        ):
            return None
        for original in (writer["task_id"], claimed.task_id):
            revised = original + ":revision"
            conn.execute(
                "INSERT INTO wc_options SELECT ?,options FROM wc_options WHERE task_id=?",
                (revised, original),
            )
            conn.execute(
                "UPDATE wc_nodes SET task_id=?,state='waiting',finding=NULL,updated_at=? "
                "WHERE partition=? AND dag_id=? AND task_id=?",
                (revised, now, part, dag, original),
            )
        return {"feedback": feedback, "draft": writer["finding"]}

    def settle_node(
        self,
        claimed: ClaimedAssignment,
        *,
        status: Literal["completed", "failed"],
        finding: str,
        publish: Callable[[sqlite3.Connection], None] | None = None,
        revision: str | None = None,
    ) -> bool:
        """Complete a node under its lease and wake ready downstream join nodes once."""
        dag_id = str(claimed.payload.get("dag_id", ""))
        node_id = str(claimed.payload.get("node_id", ""))
        part = claimed.scope.partition
        now_iso = _now_iso()

        def advance(conn: sqlite3.Connection) -> bool:
            dag = conn.execute(
                "SELECT * FROM wc_dags WHERE partition=? AND dag_id=?", (part, dag_id)
            ).fetchone()
            if dag is None or str(dag["state"]) in {"cancelled", "completed", "blocked"}:
                return False
            if dag["deadline"] and dag["deadline"] <= _now_iso():
                self._cancel_in_tx(conn, part, dag_id)
                return False
            ok = self._queue.complete_fenced(
                connection=conn,
                task_id=claimed.task_id,
                lease_owner=claimed.lease_owner,
                lease_gen=claimed.lease_gen,
                status=status,
                result={"finding": finding},
                error=finding if status == "failed" else None,
            )
            if not ok:
                # The queue row was cancelled while this worker held it: retire
                # the DAG so a fenced late result cannot strand it running.
                if conn.execute(
                    "SELECT 1 FROM wq_assignments WHERE task_id=? AND status='cancelled'",
                    (claimed.task_id,),
                ).fetchone():
                    self._cancel_in_tx(conn, part, dag_id)
                return False

            # Publish under the same lease and transaction as the dependency.
            if status == "completed" and publish is not None:
                publish(conn)
            conn.execute(
                "UPDATE wc_nodes SET state=?, finding=?, updated_at=? "
                "WHERE partition=? AND dag_id=? AND node_id=?",
                (status, finding, now_iso, part, dag_id, node_id),
            )
            correction = None
            if status == "failed" and revision and node_id == "team.verify":
                correction = self._prepare_revision(conn, claimed, revision, now_iso)
            all_nodes = conn.execute(
                "SELECT * FROM wc_nodes WHERE partition=? AND dag_id=?", (part, dag_id)
            ).fetchall()
            by_id = {str(r["node_id"]): r for r in all_nodes}

            to_enqueue: list[WorkAssignment] = []
            any_blocked = False
            for row in all_nodes:
                nstate = str(row["state"])
                if nstate != "waiting":
                    if nstate in {"failed", "blocked"}:
                        any_blocked = True
                    continue
                deps = json.loads(str(row["depends_on_json"] or "[]"))
                dep_states = [str(by_id[d]["state"]) for d in deps]
                if any(s in {"failed", "blocked", "cancelled"} for s in dep_states):
                    conn.execute(
                        "UPDATE wc_nodes SET state='blocked', updated_at=? "
                        "WHERE partition=? AND dag_id=? AND node_id=?",
                        (now_iso, part, dag_id, str(row["node_id"])),
                    )
                    any_blocked = True
                    continue
                if all(s == "completed" for s in dep_states):
                    stage = str(row["task_id"])
                    # Unique (partition, work_id, stage) join receipt ensures once-only wake.
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO wc_join_receipts(partition, work_id, stage, created_at) "
                        "VALUES (?,?,?,?)",
                        (part, claimed.scope.work_id, stage, now_iso),
                    )
                    if cur.rowcount == 0:
                        continue
                    dep_findings = {
                        d: {
                            "agent_id": str(by_id[d]["agent_id"]),
                            "finding": str(by_id[d]["finding"] or ""),
                        }
                        for d in deps
                    }
                    conn.execute(
                        "UPDATE wc_nodes SET state='queued', updated_at=? "
                        "WHERE partition=? AND dag_id=? AND node_id=?",
                        (now_iso, part, dag_id, str(row["node_id"])),
                    )
                    to_enqueue.append(
                        WorkAssignment(
                            task_id=str(row["task_id"]),
                            scope=claimed.scope,
                            agent_id=str(row["agent_id"]),
                            dependencies=tuple(deps),
                            **json.loads(
                                conn.execute(
                                    "SELECT options FROM wc_options WHERE task_id=?",
                                    (row["task_id"],),
                                ).fetchone()[0]
                            ),
                            payload={
                                "dag_id": dag_id,
                                "node_id": str(row["node_id"]),
                                "goal": str(row["goal"]),
                                "dependency_findings": dep_findings,
                                **(
                                    {"correction": correction}
                                    if correction
                                    and row["node_id"] in ("team.synthesis", "team.page")
                                    else {}
                                ),
                            },
                        )
                    )

            if any_blocked:
                # Propagate failures independently of the SQLite row order.
                while conn.execute(
                    """UPDATE wc_nodes SET state='blocked',updated_at=?
                  WHERE partition=? AND dag_id=? AND state='waiting' AND EXISTS (
                    SELECT 1 FROM json_each(wc_nodes.depends_on_json) d JOIN wc_nodes dep
                    ON dep.node_id=d.value WHERE dep.partition=wc_nodes.partition
                    AND dep.dag_id=wc_nodes.dag_id AND dep.state IN ('failed','blocked','cancelled'))""",
                    (now_iso, part, dag_id),
                ).rowcount:
                    pass
            refreshed = conn.execute(
                "SELECT state FROM wc_nodes WHERE partition=? AND dag_id=?", (part, dag_id)
            ).fetchall()
            states = [str(r["state"]) for r in refreshed]
            if all(s == "completed" for s in states):
                conn.execute(
                    "UPDATE wc_dags SET state='completed', updated_at=? WHERE partition=? AND dag_id=?",
                    (now_iso, part, dag_id),
                )
            elif any_blocked and all(
                s in {"completed", "failed", "blocked", "cancelled"} for s in states
            ):
                conn.execute(
                    "UPDATE wc_dags SET state='blocked', updated_at=? WHERE partition=? AND dag_id=?",
                    (now_iso, part, dag_id),
                )
            if (
                all(state in {"completed", "failed", "blocked", "cancelled"} for state in states)
                and conn.execute("SELECT 1 FROM wc_sessions WHERE dag_id=?", (dag_id,)).fetchone()
            ):
                summary = "\n".join(
                    f"{r['agent_id']} ({r['state']}): {r['finding'] or ''}"
                    for r in conn.execute(
                        "SELECT * FROM wc_nodes WHERE partition=? AND dag_id=? ORDER BY updated_at DESC,node_id",
                        (part, dag_id),
                    )
                )[:16000]
                if "team.verify" in by_id and ("team.page" in by_id or "team.synthesis" in by_id):
                    if any_blocked:
                        blocker = team_blocker(by_id)
                        summary = "Team verification blocked."
                        if blocker:
                            summary = (
                                f"Team verification blocked at {blocker['node_id']} "
                                f"({blocker['state']})"
                            )
                            if blocker["finding"]:
                                summary += f": {blocker['finding']}"
                            summary = summary[:16000]
                    elif "team.page" in by_id:
                        summary = "Reviewed page ready: index.html"
                    else:
                        summary = str(by_id["team.synthesis"]["finding"])
                conn.execute(
                    "UPDATE work_bindings SET state=?,answer=?,updated_at=? WHERE partition=? AND task_id=?",
                    ("blocked" if any_blocked else "completed", summary, now_iso, part, dag_id),
                )
            for item in to_enqueue:
                self._queue._enqueue_in_tx(conn, item, now_iso)
            return True

        return run_sqlite_transaction(self._db_path, advance)

    def _cancel_in_tx(self, conn: sqlite3.Connection, partition: str, dag_id: str) -> bool:
        now = _now_iso()
        args = (now, partition, dag_id)
        if not conn.execute(
            "UPDATE wc_dags SET state='cancelled',updated_at=? WHERE partition=? AND dag_id=? AND state='running'",
            args,
        ).rowcount:
            return False
        conn.execute(
            "UPDATE wc_nodes SET state='cancelled',updated_at=? WHERE partition=? AND dag_id=? AND state IN ('waiting','queued')",
            args,
        )
        conn.execute(
            "UPDATE wq_assignments SET status='cancelled',lease_owner=NULL,lease_expires_at=NULL,updated_at=? WHERE task_id IN (SELECT task_id FROM wc_nodes WHERE partition=? AND dag_id=?) AND status IN ('pending','running')",
            args,
        )
        if conn.execute("SELECT 1 FROM wc_sessions WHERE dag_id=?", (dag_id,)).fetchone():
            conn.execute(
                "UPDATE work_bindings SET state='cancelled',updated_at=? WHERE partition=? AND task_id=?",
                args,
            )
        return True

    def session(self, dag_id: str) -> str:
        conn = connect_sqlite(self._db_path)
        try:
            row = conn.execute(
                "SELECT session_id FROM wc_sessions WHERE dag_id=?", (dag_id,)
            ).fetchone()
            if not row:
                raise PilotError("forbidden")
            return str(row[0])
        finally:
            conn.close()

    def cancel_dag(self, partition: str, dag_id: str) -> bool:
        return run_sqlite_transaction(
            self._db_path, lambda c: self._cancel_in_tx(c, partition, dag_id)
        )

    def expire_deadlines(self) -> int:
        return run_sqlite_transaction(self._db_path, self._expire_in_tx)

    def _expire_in_tx(self, conn: sqlite3.Connection) -> int:
        rows = conn.execute(
            "SELECT partition,dag_id FROM wc_dags WHERE state='running' AND deadline<=?",
            (_now_iso(),),
        ).fetchall()
        return sum(self._cancel_in_tx(conn, *row) for row in rows)

    def claim_next(self, *, worker_id: str) -> ClaimedAssignment | None:
        """Retire expired DAGs in the claim transaction before leasing any node."""
        return self._queue.claim_next(worker_id=worker_id, before_select=self._expire_in_tx)

    def is_active(self, partition: str, dag_id: str) -> bool:
        """True only while the DAG may still run: running and inside its deadline."""
        conn = connect_sqlite(self._db_path)
        try:
            row = conn.execute(
                "SELECT state, deadline FROM wc_dags WHERE partition=? AND dag_id=?",
                (partition, dag_id),
            ).fetchone()
        finally:
            conn.close()
        if row is None or str(row["state"]) != "running":
            return False
        return row["deadline"] is None or str(row["deadline"]) > _now_iso()

    def dag_status(self, partition: str, dag_id: str) -> dict[str, Any]:
        conn = connect_sqlite(self._db_path)
        try:
            dag = conn.execute(
                "SELECT * FROM wc_dags WHERE partition=? AND dag_id=?", (partition, dag_id)
            ).fetchone()
            if dag is None:
                raise PilotError("not_found")
            nodes = conn.execute(
                "SELECT * FROM wc_nodes WHERE partition=? AND dag_id=? ORDER BY node_id",
                (partition, dag_id),
            ).fetchall()
            return {
                "dag_id": str(dag["dag_id"]),
                "work_id": str(dag["work_id"]),
                "thread_id": str(dag["thread_id"]),
                "state": str(dag["state"]),
                "nodes": {
                    str(r["node_id"]): {
                        "state": str(r["state"]),
                        "agent_id": str(r["agent_id"]),
                        "goal": str(r["goal"]),
                        "finding": r["finding"],
                        "depends_on": json.loads(str(r["depends_on_json"] or "[]")),
                    }
                    for r in nodes
                },
            }
        finally:
            conn.close()


__all__ = [
    "COORDINATOR_SCHEMA",
    "RequestClass",
    "WorkCoordinator",
    "WorkNode",
    "classify_request",
]
