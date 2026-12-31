"""The Agency's reusable, scoped async memory service.

One service instance serves humans, Butler, Mission Control, Forge and connected
agents. Every read resolves a server-supplied :class:`MemoryPrincipal` into a
:class:`MemoryScope` and applies it in SQL *before* ranking, counting, citing or
exporting. Nothing in this module reads HTTP cookies, opens a remote database,
or logs note content, query text, source paths or secrets.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import aiosqlite
import structlog

from agency.memory.service import ontology
from agency.memory.service.lexical import build_fts_match
from agency.memory.service.markdown import (
    MAX_SOURCES,
    MarkdownConflict,
    MarkdownInvalid,
    atomic_write,
    decode_utf8,
    markdown_path,
    parse_markdown,
    read_markdown,
    render_markdown,
    sha256_bytes,
    unlink_markdown,
)
from agency.memory.service.models import (
    KINDS,
    SAFE_ID,
    VISIBILITIES,
    MemoryConflictError,
    MemoryDeniedError,
    MemoryPrincipal,
    MemoryScope,
    MemoryValidationError,
    canonical_hash,
    extract_identifiers,
    normalize_identifier,
)
from agency.memory.service.store import MemoryStore, destination_for

logger = structlog.get_logger(__name__)

MAX_CITATIONS = 8
MAX_SNIPPET_CHARS = 320
MAX_RETRIEVED_CHARS = 8000
MAX_QUERY_CHARS = 2000
MAX_TITLE_CHARS = 500
MAX_BODY_CHARS = 100_000
MAX_BUNDLE_ITEMS = 50
_BUNDLE_PATH = re.compile(r"workspaces/[^/\\]+/records/[^/\\]+\.md\Z")
_SHA40 = re.compile(r"[0-9a-fA-F]{40}\Z")
_SHA64 = re.compile(r"[0-9a-fA-F]{64}\Z")
_REF_KINDS = frozenset({"message", "file", "forge_job", "evidence", "thread", "task", "source"})


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(12)}"


def _freshness(updated_at: str) -> str:
    try:
        stamp = datetime.fromisoformat(updated_at)
        age_days = (datetime.now(UTC) - stamp).total_seconds() / 86400
    except (ValueError, TypeError):
        return "unknown"
    if age_days <= 7:
        return "fresh"
    if age_days <= 30:
        return "aging"
    return "stale"


def _snippet(body_md: str) -> str:
    return " ".join(body_md.split())[:MAX_SNIPPET_CHARS]


def _payload_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class MemoryService:
    """Scoped memory service with a SQLite core and Markdown projection."""

    def __init__(self, db_path: str, markdown_root: str | Path | None = None) -> None:
        self._db_path = str(db_path)
        self._store = MemoryStore(db_path)
        self._root = (
            Path(markdown_root) if markdown_root is not None else Path("data/memory/markdown")
        )
        self._idem_lock = asyncio.Lock()
        self._publish_lock = asyncio.Lock()

    @property
    def store(self) -> MemoryStore:
        """Persistence seam for operator tooling and tests."""

        return self._store

    @property
    def markdown_root(self) -> Path:
        return self._root

    async def initialize(self) -> None:
        database = Path(self._db_path)
        if database.parent != Path(""):
            database.parent.mkdir(parents=True, exist_ok=True)
        await self._store.initialize()
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)

    async def close(self) -> None:
        await self._store.close()

    async def __aenter__(self) -> Self:
        await self.initialize()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # --------------------------------------------------------------- helpers

    @staticmethod
    def _authorize(principal: MemoryPrincipal, *, write: bool = False) -> MemoryScope:
        scope = MemoryScope.from_principal(principal)
        scope.authorize(write=write)
        return scope

    @staticmethod
    def _request_id(request_id: str) -> str:
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise MemoryValidationError("invalid_request_id")
        return request_id

    @staticmethod
    def _source_refs(source_refs: Any) -> list[dict[str, str]]:
        if source_refs is None:
            return []
        if not isinstance(source_refs, list) or len(source_refs) > MAX_SOURCES:
            raise MemoryValidationError("invalid_source_refs")
        result: list[dict[str, str]] = []
        for ref in source_refs:
            if not isinstance(ref, dict) or set(ref) != {"kind", "id"}:
                raise MemoryValidationError("invalid_source_refs")
            kind, identifier = ref["kind"], ref["id"]
            if (
                kind not in _REF_KINDS
                or not isinstance(identifier, str)
                or SAFE_ID.fullmatch(identifier) is None
                or "\\" in identifier
                or ".." in identifier
            ):
                raise MemoryValidationError("invalid_source_refs")
            result.append({"kind": kind, "id": identifier})
        return result

    @staticmethod
    def _identifiers(title: str, body_md: str) -> list[dict[str, str]]:
        pairs = extract_identifiers(f"{title}\n{body_md}", document=True)
        return [
            {"normalized": normalized, "source_type": source_type, "raw_value": normalized}
            for source_type, normalized in pairs
        ]

    async def _view(
        self,
        record: dict[str, Any],
        scope: MemoryScope,
        *,
        include_body: bool = False,
    ) -> dict[str, Any]:
        state = await self._store.projection_state(str(record["record_id"]))
        status = state.get("status") if state else None
        markdown_status = status if status in {"ready", "conflict", "failed"} else "pending"
        if markdown_status == "ready" and state:
            try:
                current = read_markdown(
                    markdown_path(self._root, str(record["workspace_id"]), str(record["record_id"]))
                )
            except (MarkdownInvalid, OSError):
                current = None
            if current is not None and current[0] != str(state.get("digest", "")):
                markdown_status = "conflict"
        actions = ["read", "cite", "export"]
        if scope.can_write:
            actions.extend(["revise", "withdraw"])
        item: dict[str, Any] = {
            "record_id": record["record_id"],
            "revision": int(record["revision"]),
            "kind": record["kind"],
            "title": record["title"],
            "snippet": _snippet(str(record["body_md"])),
            "source_refs": list(record.get("source_refs") or []),
            "scope_label": (
                f"{record['visibility']}:{record['workspace_id']}"
                if record["visibility"] in {"thread", "project"}
                else str(record["visibility"])
            ),
            "markdown_status": markdown_status,
            "available_actions": actions,
            "freshness": _freshness(str(record["updated_at"])),
            "lifecycle": record["lifecycle"],
            "updated_at": record["updated_at"],
            "workspace_id": record["workspace_id"],
        }
        if include_body:
            item["body_md"] = record["body_md"]
            item["owner_id"] = record["owner_id"]
            item["visibility"] = record["visibility"]
            item["thread_id"] = record.get("thread_id")
            item["project_id"] = record.get("project_id")
            item["content_hash"] = record["content_hash"]
        return item

    async def _idempotent(
        self,
        scope: MemoryScope,
        operation: str,
        request_id: str,
        payload: dict[str, Any],
        work: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        rid = self._request_id(request_id)
        digest = _payload_hash(payload)
        async with self._idem_lock:
            cached = await self._store.idempotency_get(
                scope.workspace_id, scope.principal_id, operation, rid
            )
            if cached is not None:
                if cached[0] != digest:
                    raise MemoryConflictError("idempotency_payload_conflict")
                return cached[1]
            result = await work()
            await self._store.idempotency_put(
                scope.workspace_id, scope.principal_id, operation, rid, digest, result
            )
            return result

    def _cursor(
        self, scope: MemoryScope, purpose: str, fingerprint: str, offset: int, secret: str
    ) -> str:
        payload = f"{scope.principal_id}|{scope.workspace_id}|{purpose}|{fingerprint}|{offset}"
        mac = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[
            :16
        ]
        return base64.urlsafe_b64encode(f"{payload}|{mac}".encode()).decode("ascii").rstrip("=")

    async def _cursor_offset(
        self, scope: MemoryScope, purpose: str, fingerprint: str, cursor: str | None
    ) -> int:
        if cursor is None:
            return 0
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise MemoryValidationError("invalid_cursor")
        secret = await self._store.secret()
        try:
            raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("utf-8")
            payload, mac = raw.rsplit("|", 1)
            expected = hmac.new(
                secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
            ).hexdigest()[:16]
            if not hmac.compare_digest(mac, expected):
                raise ValueError
            principal_id, workspace_id, purpose_value, fingerprint_value, offset = payload.split(
                "|", 4
            )
            if (
                principal_id != scope.principal_id
                or workspace_id != scope.workspace_id
                or purpose_value != purpose
                or fingerprint_value != fingerprint
                or not offset.isdigit()
            ):
                raise ValueError
            return int(offset)
        except (ValueError, UnicodeError) as exc:
            raise MemoryValidationError("invalid_cursor") from exc

    # ------------------------------------------------------------------ recall

    async def search(
        self,
        principal: MemoryPrincipal,
        query: str,
        scope_filter: str | None = None,
        kind: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
        *,
        review_proposals: bool = False,
    ) -> dict[str, Any]:
        """Run exact-identifier and lexical lanes over one authorized scope."""

        scope = MemoryScope.from_principal(principal)
        if not scope.can_read:
            return {"items": [], "next_cursor": None, "retrieval_status": "no_results"}
        if not isinstance(query, str) or len(query) > MAX_QUERY_CHARS:
            raise MemoryValidationError("invalid_query")
        if kind is not None and kind not in KINDS:
            raise MemoryValidationError("invalid_kind")
        if scope_filter is not None and scope_filter not in VISIBILITIES:
            raise MemoryValidationError("invalid_scope_filter")
        relation = ontology.RELATION_QUERY.fullmatch(query.strip())
        if relation:
            if cursor:
                raise MemoryValidationError("invalid_cursor")
            return await self.related(
                principal,
                relation[2],
                inverse=relation[1] == "implemented_by",
                limit=limit,
                kind=kind,
                scope_filter=scope_filter,
            )
        bounded = max(1, min(int(limit), 100))
        fingerprint = _payload_hash(
            {
                "query": query,
                "scope_filter": scope_filter,
                "kind": kind,
                "offset_scope": scope.run_id,
                "review_proposals": review_proposals,
            }
        )
        offset = await self._cursor_offset(scope, "search", fingerprint, cursor)
        where, params = scope.sql()
        if kind is not None:
            where += " AND r.kind = ?"
            params.append(kind)
        if scope_filter is not None:
            where += " AND r.visibility = ?"
            params.append(scope_filter)

        # Owner review can find a pending proposal by exact identifier.
        # Lexical search and assistant recall remain active-only.
        exact_scope = where
        where += " AND r.lifecycle='active'"
        ids = [value for _, value in extract_identifiers(query)]
        merged: list[dict[str, Any]] = []
        lexical_offset = offset
        if ids:
            placeholders = ",".join("?" for _ in ids)
            predicate = (
                "EXISTS (SELECT 1 FROM memory_identifier i WHERE i.record_id=r.id "
                f"AND i.revision=rv.revision AND i.normalized IN ({placeholders}))"
            )
            params.extend(ids)
            exact_where = (
                (
                    exact_scope + " AND r.lifecycle IN ('active', 'proposed')"
                    if review_proposals
                    else where
                )
                + " AND "
                + predicate
            )
            count = await self._store.count_records(exact_where, params)
            if not count:
                return {"items": [], "next_cursor": None, "retrieval_status": "no_results"}
            if offset < count:
                merged = await self._store.query_records(
                    exact_where, params, limit=bounded + 1, offset=offset
                )
            lexical_offset = max(0, offset - count)
            where += " AND NOT " + predicate
        degraded = False
        match = build_fts_match(query)
        if match and len(merged) <= bounded:
            try:
                merged.extend(
                    await self._store.search_fts(
                        match,
                        where,
                        params,
                        limit=bounded + 1 - len(merged),
                        offset=lexical_offset,
                        query=query,
                    )
                )
            except Exception:  # noqa: BLE001 - retain exact results on index failure
                degraded = True
                logger.warning("memory_service.fts_degraded")
        page = [row for row in merged[:bounded] if scope.may(row)]
        items: list[dict[str, Any]] = []
        citations = 0
        snippet_chars = 0
        for row in page:
            item = await self._view(row, scope)
            allowed = max(0, MAX_CITATIONS - citations)
            item["source_refs"] = item["source_refs"][:allowed]
            citations += len(item["source_refs"])
            budget = max(0, MAX_RETRIEVED_CHARS - snippet_chars)
            item["snippet"] = item["snippet"][:budget]
            snippet_chars += len(item["snippet"])
            items.append(item)
        next_cursor = (
            self._cursor(scope, "search", fingerprint, offset + bounded, await self._store.secret())
            if len(merged) > bounded
            else None
        )
        status = "degraded" if degraded else ("no_results" if not items else "ok")
        logger.info("memory_service.search", results=len(items), degraded=degraded)
        return {"items": items, "next_cursor": next_cursor, "retrieval_status": status}

    async def get(self, principal: MemoryPrincipal, record_id: str) -> dict[str, Any] | None:
        scope = MemoryScope.from_principal(principal)
        if not scope.can_read or SAFE_ID.fullmatch(record_id) is None:
            return None
        record = await self._store.get_current(record_id)
        if not record or not scope.may(record) or await self._store.has_tombstone(record_id):
            return None
        if record["lifecycle"] not in {"active", "proposed"}:
            return None
        return await self._view(record, scope, include_body=True)

    async def list_records(
        self,
        principal: MemoryPrincipal,
        kind: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        scope = MemoryScope.from_principal(principal)
        if not scope.can_read:
            return {"items": [], "next_cursor": None, "count": 0}
        if kind is not None and kind not in KINDS:
            raise MemoryValidationError("invalid_kind")
        bounded = max(1, min(int(limit), 100))
        fingerprint = _payload_hash({"kind": kind})
        offset = await self._cursor_offset(scope, "list", fingerprint, cursor)
        where, params = scope.sql()
        if kind is not None:
            where += " AND r.kind = ?"
            params.append(kind)
        rows = await self._store.query_records(where, params, limit=bounded + 1, offset=offset)
        items = [await self._view(row, scope) for row in rows[:bounded]]
        next_cursor = (
            self._cursor(scope, "list", fingerprint, offset + bounded, await self._store.secret())
            if len(rows) > bounded
            else None
        )
        return {"items": items, "next_cursor": next_cursor, "count": len(items)}

    async def link_decision(
        self,
        principal: MemoryPrincipal,
        checkpoint_id: str,
        checkpoint_revision: int,
        decision_id: str,
        decision_revision: int,
    ) -> dict[str, Any]:
        """Record an explicit review of two current revisions. Repeating the pair is idempotent."""
        scope = self._authorize(principal, write=True)
        eligible, params = ontology.eligible(scope)
        async with self._store.transaction() as conn:
            async with conn.execute(
                "SELECT v.evidence_id"
                + eligible
                + "AND c.id=? AND c.current_revision=? AND d.id=? AND d.current_revision=?",
                [*params, checkpoint_id, checkpoint_revision, decision_id, decision_revision],
            ) as cursor:
                evidence = await cursor.fetchone()
            if evidence is None:
                raise MemoryDeniedError("resource_not_found")
            await conn.execute(
                "INSERT INTO memory_relation "
                "(workspace_id,subject,subject_revision,predicate,object_id,object_revision,actor,asserted_at) "
                "VALUES (?,?,?,'implements',?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    scope.workspace_id,
                    checkpoint_id,
                    checkpoint_revision,
                    decision_id,
                    decision_revision,
                    scope.principal_id,
                    _now_iso(),
                ),
            )
        return {
            "predicate": "implements",
            "checkpoint_id": checkpoint_id,
            "checkpoint_revision": checkpoint_revision,
            "decision_id": decision_id,
            "decision_revision": decision_revision,
            "evidence_id": evidence[0],
        }

    async def related(
        self,
        principal: MemoryPrincipal,
        record_id: str,
        *,
        inverse: bool = False,
        limit: int = 5,
        kind: str | None = None,
        scope_filter: str | None = None,
    ) -> dict[str, Any]:
        """One hop from a checkpoint to decisions, or from a decision to its checkpoints."""
        scope = MemoryScope.from_principal(principal)
        eligible, params = ontology.eligible(scope, linked=True)
        anchor, target = ("d", "c") if inverse else ("c", "d")
        sql = (
            f"SELECT {target}.id, {target}.current_revision, v.evidence_id, c.id, c.current_revision, d.id, d.current_revision "
            + eligible
            + f"AND {anchor}.id=? "
        )
        params.append(record_id)
        if kind:
            sql += f"AND {target}.kind=? "
            params.append(kind)
        if scope_filter:
            sql += f"AND {target}.visibility=? "
            params.append(scope_filter)
        await self.initialize()
        async with self._store.connection.execute(
            sql + "ORDER BY e.asserted_at DESC, e.subject, e.object_id LIMIT ?",
            [*params, max(1, min(limit, 5))],
        ) as cursor:
            rows = await cursor.fetchall()
        items = []
        for row in rows:
            record = await self._store.get_current(row[0])
            origin = await self._store.get_current(record_id)
            if any(
                not r or not scope.may(r) or r["lifecycle"] != "active" or r["revision"] != rev
                for r, rev in ((record, row[1]), (origin, row[6] if inverse else row[4]))
            ):
                continue
            item = await self._view(record, scope)
            item["relation"] = {
                "predicate": "implements",
                "checkpoint_id": row[3],
                "checkpoint_revision": row[4],
                "decision_id": row[5],
                "decision_revision": row[6],
                "evidence_id": row[2],
            }
            items.append(item)
        return {
            "items": items,
            "next_cursor": None,
            "retrieval_status": "ok" if items else "no_results",
        }

    async def agent_context(
        self, principal: MemoryPrincipal, query: str = "", limit: int = 8
    ) -> dict[str, Any]:
        """Agent injection seam: a bounded projection of the same scoped recall."""

        scope = MemoryScope.from_principal(principal)
        if not scope.can_read:
            return {"items": [], "citation_count": 0, "token_budget": 2000, "status": "no_results"}
        if query:
            result = await self.search(principal, query, limit=limit)
        else:
            where, params = scope.sql()
            rows = await self._store.query_records(
                where + " AND r.lifecycle='active'", params, limit=max(1, min(limit, 100))
            )
            result = {
                "items": [await self._view(row, scope) for row in rows if scope.may(row)],
                "retrieval_status": "ok" if rows else "no_results",
            }
        # A UTF-8 byte ceiling conservatively bounds byte-level tokenizers, including JSON fields.
        items: list[dict[str, Any]] = []
        citations = 0
        for item in result["items"]:
            item["source_refs"] = item["source_refs"][: MAX_CITATIONS - citations]
            while len(json.dumps([*items, item], ensure_ascii=False).encode()) > 2000:
                if len(item["snippet"]) > 64:
                    item["snippet"] = item["snippet"][:-64]
                elif len(item["source_refs"]) > 1:
                    item["source_refs"].pop()
                elif len(item["title"]) > 64:
                    item["title"] = item["title"][:-64]
                else:
                    break
            else:
                citations += len(item["source_refs"])
                items.append(item)
                continue
            break
        return {
            "items": items,
            "citation_count": citations,
            "token_budget": 2000,
            "status": result["retrieval_status"],
        }

    # --------------------------------------------------------------- lifecycle

    async def propose(
        self,
        principal: MemoryPrincipal,
        request_id: str,
        kind: str,
        title: str,
        body_md: str,
        source_refs: list[dict[str, str]],
        target_scope: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        if kind not in KINDS:
            raise MemoryValidationError("invalid_kind")
        if not isinstance(title, str) or not 1 <= len(title) <= MAX_TITLE_CHARS:
            raise MemoryValidationError("invalid_title")
        if not isinstance(body_md, str) or not 1 <= len(body_md) <= MAX_BODY_CHARS:
            raise MemoryValidationError("invalid_body")
        refs = self._source_refs(source_refs)
        visibility, thread_id, project_id = self._resolve_target(scope, target_scope)
        payload = {
            "kind": kind,
            "title": title,
            "body_md": body_md,
            "source_refs": refs,
            "target_scope": target_scope,
        }
        record_id = _new_id("mem")

        async def work() -> dict[str, Any]:
            now = _now_iso()
            record = {
                "id": record_id,
                "workspace_id": scope.workspace_id,
                "owner_id": scope.principal_id,
                "visibility": visibility,
                "thread_id": thread_id,
                "project_id": project_id,
                "kind": kind,
                "source_authority": "ams",
                "current_revision": 1,
                "lifecycle": "proposed",
                "created_at": now,
                "updated_at": now,
            }
            revision = {
                "revision": 1,
                "title": title,
                "body_md": body_md,
                "source_refs": refs,
                "actor": scope.principal_id,
                "event_at": now,
                "content_hash": canonical_hash(title, body_md),
                "supersedes": None,
            }
            ok = await self._store.commit_revision(
                record, revision, self._identifiers(title, body_md), None, 0
            )
            if not ok:
                raise MemoryConflictError("record_conflict")
            logger.info("memory_service.proposed", record_id=record_id, kind=kind)
            return {
                "record_id": record_id,
                "revision": 1,
                "lifecycle": "proposed",
                "kind": kind,
                "title": title,
                "markdown_status": "pending",
            }

        return await self._idempotent(scope, "propose", request_id, payload, work)

    @staticmethod
    def _resolve_target(
        scope: MemoryScope, target: dict[str, Any] | str | None
    ) -> tuple[str, str | None, str | None]:
        if target is None:
            return "private", scope.thread_id, scope.project_id
        if isinstance(target, str):
            visibility = target
            thread_id = scope.thread_id
            project_id = scope.project_id
        elif isinstance(target, dict):
            visibility = target.get("visibility", "private")
            thread_id = target.get("thread_id", scope.thread_id)
            project_id = target.get("project_id", scope.project_id)
        else:
            raise MemoryValidationError("invalid_target_scope")
        if visibility not in VISIBILITIES:
            raise MemoryValidationError("invalid_visibility")
        if visibility == "thread":
            if not thread_id or thread_id != scope.thread_id:
                raise MemoryDeniedError("resource_not_found")
            return visibility, thread_id, None
        if visibility == "project":
            if not project_id or project_id != scope.project_id:
                raise MemoryDeniedError("resource_not_found")
            return visibility, None, project_id
        if visibility == "workspace":
            return visibility, None, None
        return visibility, None, None

    async def _fresh_record(
        self, scope: MemoryScope, record_id: str, *, expected: str
    ) -> dict[str, Any]:
        record = await self._store.get_current(record_id)
        if not record or not scope.may(record):
            raise MemoryDeniedError("resource_not_found")
        if expected == "proposed" and record["lifecycle"] != "proposed":
            return await self._view(record, scope, include_body=True)
        if expected == "active" and record["lifecycle"] != "active":
            return await self._view(record, scope, include_body=True)
        return record

    async def approve(
        self, principal: MemoryPrincipal, record_id: str, request_id: str, expected_revision: int
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        payload = {"record_id": record_id, "expected_revision": expected_revision}

        async def work() -> dict[str, Any]:
            async with self._publish_lock:
                record = await self._fresh_record(scope, record_id, expected="proposed")
                if record["lifecycle"] != "proposed":
                    raise MemoryConflictError("revision_conflict", record)
                now = _now_iso()
                revision_number = int(record["current_revision"]) + 1
                advanced = {
                    **record,
                    "lifecycle": "active",
                    "current_revision": revision_number,
                    "updated_at": now,
                }
                revision = {
                    "revision": revision_number,
                    "title": record["title"],
                    "body_md": record["body_md"],
                    "source_refs": record.get("source_refs") or [],
                    "actor": scope.principal_id,
                    "event_at": now,
                    "content_hash": record["content_hash"],
                    "supersedes": None,
                }
                event = {
                    "operation": "publish",
                    "destination": destination_for(scope.workspace_id),
                    "created_at": now,
                }
                ok = await self._store.commit_revision(
                    advanced,
                    revision,
                    self._identifiers(record["title"], record["body_md"]),
                    event,
                    expected_revision,
                )
                if not ok:
                    raise MemoryConflictError(
                        "revision_conflict",
                        await self._view(await self._store.get_current(record_id), scope),
                    )
            logger.info("memory_service.approved", record_id=record_id, revision=revision_number)
            return {
                "record_id": record_id,
                "revision": revision_number,
                "lifecycle": "active",
                "markdown_status": "pending",
            }

        return await self._idempotent(scope, "approve", request_id, payload, work)

    async def revise(
        self,
        principal: MemoryPrincipal,
        record_id: str,
        request_id: str,
        expected_revision: int,
        title: str | None = None,
        body_md: str | None = None,
        base_digest: str | None = None,
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        if title is not None and not 1 <= len(title) <= MAX_TITLE_CHARS:
            raise MemoryValidationError("invalid_title")
        if body_md is not None and not 1 <= len(body_md) <= MAX_BODY_CHARS:
            raise MemoryValidationError("invalid_body")
        payload = {
            "record_id": record_id,
            "expected_revision": expected_revision,
            "title": title,
            "body_md": body_md,
            "base_digest": base_digest,
        }

        async def work() -> dict[str, Any]:
            async with self._publish_lock:
                record = await self._fresh_record(scope, record_id, expected="active")
                if record["lifecycle"] != "active":
                    raise MemoryConflictError("revision_conflict", record)
                new_title = record["title"] if title is None else title
                new_body = record["body_md"] if body_md is None else body_md
                now = _now_iso()
                revision_number = int(record["current_revision"]) + 1
                advanced = {**record, "current_revision": revision_number, "updated_at": now}
                revision = {
                    "revision": revision_number,
                    "title": new_title,
                    "body_md": new_body,
                    "source_refs": record.get("source_refs") or [],
                    "actor": scope.principal_id,
                    "event_at": now,
                    "content_hash": canonical_hash(new_title, new_body),
                    "supersedes": expected_revision,
                }
                event = {
                    "operation": "publish",
                    "destination": destination_for(scope.workspace_id),
                    "expected_digest": base_digest,
                    "created_at": now,
                }
                ok = await self._store.commit_revision(
                    advanced,
                    revision,
                    self._identifiers(new_title, new_body),
                    event,
                    expected_revision,
                )
                if not ok:
                    raise MemoryConflictError(
                        "revision_conflict",
                        await self._view(await self._store.get_current(record_id), scope),
                    )
            logger.info("memory_service.revised", record_id=record_id, revision=revision_number)
            return {
                "record_id": record_id,
                "revision": revision_number,
                "lifecycle": "active",
                "markdown_status": "pending",
            }

        return await self._idempotent(scope, "revise", request_id, payload, work)

    async def withdraw(
        self, principal: MemoryPrincipal, record_id: str, request_id: str, expected_revision: int
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        payload = {"record_id": record_id, "expected_revision": expected_revision}

        async def work() -> dict[str, Any]:
            async with self._publish_lock:
                record = await self._fresh_record(scope, record_id, expected="active")
                if record["lifecycle"] != "active":
                    raise MemoryConflictError("revision_conflict", record)
                ok = await self._store.withdraw(
                    record_id,
                    expected_revision,
                    scope.principal_id,
                    {"record_id": record_id, "actor": scope.principal_id},
                )
                if not ok:
                    raise MemoryConflictError(
                        "revision_conflict",
                        await self._view(await self._store.get_current(record_id), scope),
                    )
            logger.info("memory_service.withdrawn", record_id=record_id)
            return {
                "record_id": record_id,
                "revision": expected_revision,
                "lifecycle": "withdrawn",
                "markdown_status": "pending",
                "withdrawn": True,
            }

        return await self._idempotent(scope, "withdraw", request_id, payload, work)

    # ----------------------------------------------------------------- sources

    @staticmethod
    def _safe_root(root: str | Path) -> Path:
        if not isinstance(root, (str, Path)) or not str(root).strip():
            raise MemoryValidationError("invalid_source_root")
        candidate = Path(root).resolve(strict=True)
        if not candidate.is_dir() or candidate.is_symlink():
            raise MemoryValidationError("invalid_source_root")
        for part in candidate.parents:
            if part.is_symlink():
                raise MemoryValidationError("unsafe_source_root")
        return candidate

    async def register_source(
        self,
        principal: MemoryPrincipal,
        request_id: str,
        root: str | Path,
        visibility: str,
        include_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        if visibility not in VISIBILITIES:
            raise MemoryValidationError("invalid_visibility")
        paths = include_paths or []
        if (
            not isinstance(paths, list)
            or len(paths) > 100
            or any(
                not isinstance(path, str)
                or not path
                or len(path) > 256
                or path.startswith(("/", "\\"))
                or ".." in path.split("/")
                or "\\" in path
                for path in paths
            )
        ):
            raise MemoryValidationError("invalid_include_paths")
        candidate = self._safe_root(root)
        source_id = _new_id("src")
        now = _now_iso()
        await self._store.register_source(
            {
                "id": source_id,
                "workspace_id": scope.workspace_id,
                "owner_id": scope.principal_id,
                "visibility": visibility,
                "root_path": str(candidate),
                "public_ref": f"source://{source_id}",
                "origin": "registered_markdown",
                "include_paths": paths,
                "created_at": now,
                "updated_at": now,
            }
        )
        logger.info("memory_service.source_registered", source_id=source_id)
        return {
            "source_id": source_id,
            "public_ref": f"source://{source_id}",
            "workspace_id": scope.workspace_id,
            "visibility": visibility,
            "include_paths": paths,
            "status": "active",
        }

    @staticmethod
    def _parse_source_file(text: str, relative: str) -> tuple[str, str, list[dict[str, str]]]:
        """Parse an authored Markdown file with optional closed-schema frontmatter."""

        if text.startswith("---\n"):
            parsed = parse_markdown(text)
            return parsed["title"], parsed["body_md"], parsed["source_refs"]
        body = text.strip("\n")
        if not body:
            raise MarkdownInvalid("empty_document")
        title = next(
            (line.lstrip("# ").strip() for line in body.splitlines() if line.strip()), relative
        )
        return title[:MAX_TITLE_CHARS], body, [{"kind": "file", "id": relative}]

    async def sync_source(
        self, principal: MemoryPrincipal, source_id: str, request_id: str
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        source = await self._store.get_source(source_id)
        if not source or source.get("status") != "active":
            raise MemoryDeniedError("resource_not_found")
        if source["workspace_id"] != scope.workspace_id or not scope.may(
            {
                "workspace_id": source["workspace_id"],
                "owner_id": source["owner_id"],
                "visibility": source["visibility"],
            }
        ):
            raise MemoryDeniedError("resource_not_found")
        payload = {"source_id": source_id}

        async def work() -> dict[str, Any]:
            root = Path(str(source["root_path"]))
            counts = {"added": 0, "updated": 0, "unchanged": 0, "errors": 0}
            digests: list[str] = []
            if not root.is_dir() or root.is_symlink():
                logger.warning("memory_service.source_unreachable", source_id=source_id)
                return {
                    "source_id": source_id,
                    "available": False,
                    "reason": "source_unreachable",
                    **counts,
                }
            includes = list(source.get("include_paths") or [])
            for directory, subdirs, filenames in os.walk(root, followlinks=False):
                subdirs[:] = [name for name in subdirs if not (Path(directory) / name).is_symlink()]
                for filename in sorted(filenames):
                    if not filename.endswith(".md"):
                        continue
                    path = Path(directory) / filename
                    relative = path.relative_to(root).as_posix()
                    if path.is_symlink() or not path.resolve().is_relative_to(root):
                        counts["errors"] += 1
                        continue
                    if includes and not any(relative.startswith(prefix) for prefix in includes):
                        continue
                    try:
                        data = path.read_bytes()
                        if len(data) > 512_000:
                            raise MarkdownInvalid("source_file_too_large")
                        title, body, refs = self._parse_source_file(decode_utf8(data), relative)
                        digest = sha256_bytes(data)
                        digests.append(digest)
                        record_id = (
                            "doc_" + hashlib.sha256(relative.encode("utf-8")).hexdigest()[:16]
                        )
                        existing = await self._store.get_current(record_id)
                        content_hash = canonical_hash(title, body)
                        if (
                            existing
                            and existing["content_hash"] == content_hash
                            and existing.get("source_manifest_id") == digest
                        ):
                            counts["unchanged"] += 1
                            continue
                        now = _now_iso()
                        record = {
                            "id": record_id,
                            "workspace_id": scope.workspace_id,
                            "owner_id": source["owner_id"],
                            "visibility": source["visibility"],
                            "thread_id": scope.thread_id
                            if source["visibility"] == "thread"
                            else None,
                            "project_id": scope.project_id
                            if source["visibility"] == "project"
                            else None,
                            "kind": "document",
                            "source_authority": "markdown",
                            "current_revision": (int(existing["current_revision"]) + 1)
                            if existing
                            else 1,
                            "lifecycle": "active",
                            "created_at": existing["created_at"] if existing else now,
                            "updated_at": now,
                        }
                        revision_number = record["current_revision"]
                        revision = {
                            "revision": revision_number,
                            "title": title,
                            "body_md": body,
                            "source_manifest_id": digest,
                            "source_refs": refs,
                            "actor": scope.principal_id,
                            "event_at": now,
                            "content_hash": content_hash,
                            "supersedes": revision_number - 1 if existing else None,
                        }
                        ok = await self._store.commit_revision(
                            record,
                            revision,
                            self._identifiers(title, body),
                            {
                                "operation": "publish",
                                "destination": destination_for(scope.workspace_id),
                                "created_at": now,
                            },
                            int(existing["current_revision"]) if existing else 0,
                        )
                        if not ok:
                            counts["errors"] += 1
                            continue
                        counts["updated" if existing else "added"] += 1
                    except (MarkdownInvalid, OSError):
                        counts["errors"] += 1
                        continue
            cursor = _now_iso()
            await self._store.set_source_cursor(
                source_id, hashlib.sha256("".join(sorted(digests)).encode()).hexdigest(), cursor
            )
            logger.info("memory_service.source_synced", source_id=source_id, added=counts["added"])
            return {"source_id": source_id, "available": True, "cursor": cursor, **counts}

        return await self._idempotent(scope, "sync_source", request_id, payload, work)

    # ------------------------------------------------------- export / import

    async def export_bundle(
        self, principal: MemoryPrincipal, record_ids: list[str] | None = None
    ) -> dict[str, Any]:
        scope = MemoryScope.from_principal(principal)
        if not scope.can_read:
            return {"manifest": {"items": [], "count": 0}, "files": {}}
        where, params = scope.sql()
        requested = record_ids if record_ids is not None else None
        if requested is not None:
            if len(requested) > MAX_BUNDLE_ITEMS:
                raise MemoryValidationError("too_many_records")
            safe = [rid for rid in requested if isinstance(rid, str) and SAFE_ID.fullmatch(rid)]
            if not safe:
                return {"manifest": {"items": [], "count": 0}, "files": {}}
            where += " AND r.id IN (" + ", ".join("?" for _ in safe) + ")"
            params.extend(safe)
        rows = await self._store.query_records(where, params, limit=MAX_BUNDLE_ITEMS)
        manifest_items: list[dict[str, Any]] = []
        files: dict[str, str] = {}
        for row in rows:
            if not scope.may(row) or await self._store.has_tombstone(str(row["record_id"])):
                continue
            text = render_markdown(row)
            target = markdown_path(self._root, str(row["workspace_id"]), str(row["record_id"]))
            relative = target.relative_to(self._root.resolve()).as_posix()
            files[relative] = text
            manifest_items.append(
                {
                    "id": row["record_id"],
                    "kind": row["kind"],
                    "revision": int(row["revision"]),
                    "visibility": row["visibility"],
                    "origin": row["source_authority"],
                    "title": row["title"],
                    "digest": sha256_bytes(text.encode("utf-8")),
                    "path": relative,
                    "source_refs": list(row.get("source_refs") or [])[:MAX_CITATIONS],
                }
            )
        manifest = {
            "schema": "agency-memory-bundle/v1",
            "workspace_id": scope.workspace_id,
            "exported_at": _now_iso(),
            "count": len(manifest_items),
            "items": manifest_items,
        }
        logger.info("memory_service.exported", count=len(manifest_items))
        return {"manifest": manifest, "files": files}

    @staticmethod
    def _bundle_item(item: dict[str, Any], text: str) -> dict[str, Any]:
        parsed = parse_markdown(text)
        if parsed["id"] != item.get("id") or parsed["revision"] != item.get("revision"):
            raise MemoryValidationError("bundle_identity_mismatch")
        if _SHA64.fullmatch(str(item.get("digest", ""))) is None:
            raise MemoryValidationError("invalid_bundle_digest")
        if sha256_bytes(text.encode("utf-8")) != item["digest"]:
            raise MemoryValidationError("bundle_digest_mismatch")
        return {
            "id": parsed["id"],
            "revision": parsed["revision"],
            "kind": parsed["kind"],
            "visibility": parsed["visibility"],
            "title": parsed["title"],
            "body_md": parsed["body_md"],
            "updated_at": parsed["updated_at"],
            "source_refs": parsed["source_refs"],
            "digest": item["digest"],
            "path": item["path"],
        }

    async def import_preview(
        self, principal: MemoryPrincipal, bundle: dict[str, Any]
    ) -> dict[str, Any]:
        scope = MemoryScope.from_principal(principal)
        if not scope.can_read:
            return {"items": [], "conflicts": [], "preview_hash": "", "target_workspace": None}
        if not isinstance(bundle, dict):
            raise MemoryValidationError("invalid_bundle")
        declared = bundle.get("schema")
        if declared is None and isinstance(bundle.get("manifest"), dict):
            declared = bundle["manifest"].get("schema")
        if declared != "agency-memory-bundle/v1":
            raise MemoryValidationError("invalid_bundle")
        manifest = bundle.get("manifest")
        files = bundle.get("files")
        if not isinstance(manifest, dict) or not isinstance(files, dict):
            raise MemoryValidationError("invalid_bundle")
        items_raw = manifest.get("items")
        if not isinstance(items_raw, list) or len(items_raw) > MAX_BUNDLE_ITEMS:
            raise MemoryValidationError("invalid_bundle_items")
        normalized: list[dict[str, Any]] = []
        conflicts: list[dict[str, str]] = []
        for item in items_raw:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise MemoryValidationError("invalid_bundle_item")
            path_value = item["path"]
            if _BUNDLE_PATH.fullmatch(path_value) is None or ".." in path_value:
                raise MemoryValidationError("bundle_path_escape")
            text = files.get(path_value)
            if not isinstance(text, str):
                raise MemoryValidationError("bundle_file_missing")
            normalized_item = self._bundle_item(item, text)
            if (
                normalized_item["id"] not in path_value
                or SAFE_ID.fullmatch(normalized_item["id"]) is None
            ):
                raise MemoryValidationError("bundle_path_escape")
            if manifest.get("workspace_id") != scope.workspace_id:
                conflicts.append({"id": normalized_item["id"], "reason": "workspace_scope"})
            if normalized_item["visibility"] not in VISIBILITIES:
                conflicts.append({"id": normalized_item["id"], "reason": "invalid_visibility"})
            existing = await self._store.get_current(normalized_item["id"])
            if await self._store.has_tombstone(normalized_item["id"]):
                conflicts.append({"id": normalized_item["id"], "reason": "tombstoned"})
            elif existing:
                if not scope.may(existing):
                    conflicts.append({"id": normalized_item["id"], "reason": "not_visible"})
                elif int(existing["current_revision"]) != normalized_item["revision"] - 1 and (
                    existing["content_hash"]
                    != canonical_hash(normalized_item["title"], normalized_item["body_md"])
                ):
                    conflicts.append({"id": normalized_item["id"], "reason": "revision_conflict"})
                elif existing["visibility"] != normalized_item["visibility"]:
                    conflicts.append({"id": normalized_item["id"], "reason": "scope_widening"})
            normalized.append(normalized_item)
        preview_hash = _payload_hash({"items": normalized, "workspace_id": scope.workspace_id})
        return {
            "items": normalized,
            "conflicts": conflicts,
            "preview_hash": preview_hash,
            "target_workspace": scope.workspace_id,
        }

    async def import_apply(
        self,
        principal: MemoryPrincipal,
        request_id: str,
        preview_hash: str,
        bundle: dict[str, Any],
        target_workspace: str | None = None,
    ) -> dict[str, Any]:
        scope = self._authorize(principal, write=True)
        self._request_id(request_id)
        if target_workspace is not None and target_workspace != scope.workspace_id:
            raise MemoryDeniedError("resource_not_found")
        preview = await self.import_preview(principal, bundle)
        if preview["conflicts"]:
            raise MemoryConflictError("preview_conflict", {"conflicts": preview["conflicts"]})
        if not isinstance(preview_hash, str) or not hmac.compare_digest(
            preview_hash, str(preview["preview_hash"])
        ):
            raise MemoryConflictError("preview_hash_conflict")
        payload = {
            "preview_hash": preview_hash,
            "items": preview["items"],
            "target_workspace": target_workspace,
        }

        async def work() -> dict[str, Any]:
            applied: list[str] = []
            revisions: list[int] = []
            async with self._publish_lock:
                for item in preview["items"]:
                    record_id = item["id"]
                    existing = await self._store.get_current(record_id)
                    if await self._store.has_tombstone(record_id):
                        raise MemoryConflictError("tombstoned_record")
                    expected = int(existing["current_revision"]) if existing else 0
                    target_revision = int(item["revision"])
                    if expected and expected != target_revision - 1:
                        raise MemoryConflictError(
                            "revision_conflict",
                            await self._view(existing, scope, include_body=True),
                        )
                    now = _now_iso()
                    record = {
                        "id": record_id,
                        "workspace_id": scope.workspace_id,
                        "owner_id": existing["owner_id"] if existing else scope.principal_id,
                        "visibility": item["visibility"],
                        "thread_id": existing.get("thread_id") if existing else scope.thread_id,
                        "project_id": existing.get("project_id") if existing else scope.project_id,
                        "kind": item["kind"],
                        "source_authority": "markdown",
                        "current_revision": target_revision,
                        "lifecycle": "active",
                        "created_at": existing["created_at"] if existing else now,
                        "updated_at": now,
                    }
                    revision = {
                        "revision": target_revision,
                        "title": item["title"],
                        "body_md": item["body_md"],
                        "source_manifest_id": item["digest"],
                        "source_refs": item["source_refs"],
                        "actor": scope.principal_id,
                        "event_at": now,
                        "content_hash": canonical_hash(item["title"], item["body_md"]),
                        "supersedes": target_revision - 1 if target_revision > 1 else None,
                    }
                    ok = await self._store.commit_revision(
                        record,
                        revision,
                        self._identifiers(item["title"], item["body_md"]),
                        {
                            "operation": "publish",
                            "destination": destination_for(scope.workspace_id),
                            "created_at": now,
                        },
                        expected,
                    )
                    if not ok:
                        raise MemoryConflictError(
                            "revision_conflict",
                            await self._view(await self._store.get_current(record_id), scope),
                        )
                    applied.append(record_id)
                    revisions.append(target_revision)
            logger.info("memory_service.imported", count=len(applied))
            return {
                "applied": applied,
                "revisions": revisions,
                "count": len(applied),
                "markdown_status": "pending",
            }

        return await self._idempotent(scope, "import_apply", request_id, payload, work)

    # ------------------------------------------------------------- projection

    async def project_pending(self, max_events: int = 100) -> dict[str, Any]:
        """Process committed projection events idempotently, one at a time."""

        if not isinstance(max_events, int) or not 1 <= max_events <= 500:
            raise MemoryValidationError("invalid_max_events")
        events = await self._store.pending_events(max_events)
        outcome = {"processed": 0, "published": 0, "cleaned": 0, "conflicts": 0, "failed": 0}
        for event in events:
            event_id = int(event["event_id"])
            record_id = str(event["record_id"])
            workspace_id = str(event["workspace_id"]) if "workspace_id" in event else ""
            try:
                async with self._publish_lock:
                    if event["operation"] == "cleanup":
                        state = await self._store.projection_state(record_id)
                        destination = markdown_path(
                            self._root,
                            state.get("workspace_id", workspace_id or "unknown"),
                            record_id,
                        )
                        if state.get("digest"):
                            current = read_markdown(destination)
                            if current is None or current[0] == state["digest"]:
                                unlink_markdown(destination)
                        await self._store.mark_event(event_id, "done")
                        outcome["cleaned"] += 1
                        outcome["processed"] += 1
                        continue
                    record = await self._store.get_current(record_id)
                    if (
                        record
                        and record["lifecycle"] == "active"
                        and int(record["revision"]) > int(event["revision"])
                    ):
                        # A newer committed revision owns publication. Never
                        # overwrite it with an older queued copy.
                        await self._store.mark_event(event_id, "superseded")
                        outcome["processed"] += 1
                        continue
                    if (
                        not record
                        or record["lifecycle"] != "active"
                        or int(record["revision"]) != int(event["revision"])
                    ):
                        await self._store.mark_event(event_id, "failed", "stale_revision")
                        outcome["failed"] += 1
                        outcome["processed"] += 1
                        continue
                    if await self._store.has_tombstone(record_id):
                        await self._store.mark_event(event_id, "failed", "tombstoned")
                        outcome["failed"] += 1
                        outcome["processed"] += 1
                        continue
                    text = render_markdown(record)
                    destination = markdown_path(self._root, str(record["workspace_id"]), record_id)
                    state = await self._store.projection_state(record_id)
                    expected = event.get("expected_digest") or state.get("digest")
                    try:
                        digest = atomic_write(
                            destination,
                            text.encode("utf-8"),
                            expected if isinstance(expected, str) else None,
                        )
                    except MarkdownConflict as conflict:
                        await self._store.set_projection_state(
                            record_id,
                            str(record["workspace_id"]),
                            int(record["revision"]),
                            conflict.current_digest or "",
                            "conflict",
                        )
                        await self._store.mark_event(event_id, "conflict", "external_edit")
                        outcome["conflicts"] += 1
                        outcome["processed"] += 1
                        continue
                    await self._store.set_projection_state(
                        record_id,
                        str(record["workspace_id"]),
                        int(record["revision"]),
                        digest,
                        "ready",
                    )
                    await self._store.mark_event(event_id, "done")
                    outcome["published"] += 1
                    outcome["processed"] += 1
            except OSError as exc:
                # Retryable publication failure: keep the event queued so a
                # restart after the rename reconciles byte-identical files.
                await self._store.mark_event(event_id, "pending", type(exc).__name__)
                outcome["failed"] += 1
                outcome["processed"] += 1
            except MarkdownInvalid as exc:
                await self._store.mark_event(event_id, "failed", type(exc).__name__)
                outcome["failed"] += 1
                outcome["processed"] += 1
        logger.info("memory_service.projected", **outcome)
        return outcome

    # ------------------------------------------------------------ checkpoints

    @staticmethod
    def _verify_forge_record(
        job_id: str, forge_record: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(forge_record, dict):
            return None, "forge_record_unavailable"
        if forge_record.get("job_id") != job_id:
            return None, "job_identity_mismatch"
        if forge_record.get("status") != "passed" and forge_record.get("verdict") not in {
            "PASS",
            "PASSED",
        }:
            return None, "verdict_not_passed"
        if str(forge_record.get("lease_status", "active")) == "stale":
            return None, "stale_lease"
        required = {
            "base_sha": _SHA40,
            "candidate_sha": _SHA40,
            "candidate_tree": _SHA40,
            "report_digest": _SHA64,
            "contract_digest": _SHA64,
        }
        verified: dict[str, Any] = {"job_id": job_id}
        for field, pattern in required.items():
            value = forge_record.get(field)
            if not isinstance(value, str) or pattern.fullmatch(value) is None:
                return None, f"{field}_unverified"
            verified[field] = value.lower()
        evidence_ref = forge_record.get("evidence_ref")
        if not isinstance(evidence_ref, str) or SAFE_ID.fullmatch(evidence_ref) is None:
            return None, "evidence_reference_unverified"
        verified["evidence_ref"] = evidence_ref
        if verified["candidate_sha"] == verified["report_digest"]:
            return None, "digest_relabelled_as_sha"
        return verified, None

    async def checkpoint(
        self, principal: MemoryPrincipal, job_id: str, forge_record: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Project a verified Forge record into an authorized checkpoint record."""

        scope = MemoryScope.from_principal(principal)
        if not scope.can_read or SAFE_ID.fullmatch(job_id) is None:
            return {"available": False, "reason": "resource_not_found"}
        verified, reason = self._verify_forge_record(job_id, forge_record or {})
        if verified is None or reason is not None:
            logger.info("memory_service.checkpoint_unavailable", reason=reason)
            return {"available": False, "reason": reason or "verification_failed"}
        if not scope.can_write:
            return {"available": False, "reason": "write_authority_required", **verified}
        record_id = "mem_chk_" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:16]
        title = f"Forge checkpoint {job_id}"
        body_md = "\n".join(
            [
                f"Verified Forge checkpoint for {job_id}.",
                "",
                f"- Base: {verified['base_sha']}",
                f"- Candidate: {verified['candidate_sha']}",
                f"- Tree: {verified['candidate_tree']}",
                f"- Report digest: {verified['report_digest']}",
                f"- Contract digest: {verified['contract_digest']}",
                f"- Evidence: {verified['evidence_ref']}",
            ]
        )
        refs = [
            {"kind": "forge_job", "id": job_id},
            {"kind": "evidence", "id": verified["evidence_ref"]},
        ]
        content_hash = canonical_hash(title, body_md)
        async with self._publish_lock:
            existing = await self._store.get_current(record_id)
            if existing and (
                not scope.may(existing)
                or existing["lifecycle"] != "active"
                or existing.get("project_id") != scope.project_id
            ):
                return {"available": False, "reason": "resource_not_found"}

            async def mark_verified(conn: aiosqlite.Connection) -> None:
                await conn.execute(
                    "INSERT OR REPLACE INTO memory_verified_checkpoint VALUES (?,?,?)",
                    (record_id, revision_number, verified["evidence_ref"]),
                )

            if existing and existing["content_hash"] == content_hash:
                revision_number = int(existing["revision"])
                async with self._store.transaction() as conn:
                    await mark_verified(conn)
            else:
                expected = int(existing["current_revision"]) if existing else 0
                revision_number = expected + 1
                now = _now_iso()
                visibility = "project" if scope.project_id else "workspace"
                record = {
                    "id": record_id,
                    "workspace_id": scope.workspace_id,
                    "owner_id": scope.principal_id,
                    "visibility": visibility,
                    "thread_id": None,
                    "project_id": scope.project_id,
                    "kind": "checkpoint",
                    "source_authority": "ams",
                    "current_revision": revision_number,
                    "lifecycle": "active",
                    "created_at": existing["created_at"] if existing else now,
                    "updated_at": now,
                }
                revision = {
                    "revision": revision_number,
                    "title": title,
                    "body_md": body_md,
                    "source_refs": refs,
                    "actor": scope.principal_id,
                    "event_at": now,
                    "content_hash": content_hash,
                    "supersedes": expected or None,
                }
                identifiers = [
                    {
                        "normalized": normalize_identifier(job_id, "checkpoint"),
                        "source_type": "checkpoint",
                        "raw_value": job_id,
                    },
                    {
                        "normalized": verified["candidate_sha"],
                        "source_type": "sha",
                        "raw_value": verified["candidate_sha"],
                    },
                    {
                        "normalized": verified["report_digest"],
                        "source_type": "sha",
                        "raw_value": verified["report_digest"],
                    },
                ]
                ok = await self._store.commit_revision(
                    record,
                    revision,
                    identifiers,
                    {
                        "operation": "publish",
                        "destination": destination_for(scope.workspace_id),
                        "created_at": now,
                    },
                    expected,
                    on_commit=mark_verified,
                )
                if not ok:
                    return {"available": False, "reason": "revision_conflict", **verified}
        logger.info("memory_service.checkpoint_verified", job_id=job_id)
        return {
            "available": True,
            "record_id": record_id,
            "revision": revision_number,
            "markdown_status": "pending",
            "verified_at": _now_iso(),
            **verified,
        }

    # ----------------------------------------------------------------- health

    async def health(self) -> dict[str, Any]:
        counts = await self._store.health_counts()
        return {
            "db": await self._store.check_ready(),
            "fts": await self._store.fts_ready(),
            "watermark": counts["watermark"],
            "queue_age": counts["queue_age"],
            "conflicts": counts["conflicts"],
            "sources": counts["sources"],
        }


__all__ = ["MAX_CITATIONS", "MAX_RETRIEVED_CHARS", "MemoryService"]
