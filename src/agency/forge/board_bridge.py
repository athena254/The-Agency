"""Explicit, owner-approved excerpts and minimal committed Forge events.

Board -> Forge: :func:`prepare` re-reads the reviewed snapshot from the board
and refuses any excerpt that is not a verbatim, redacted post body.

Forge -> Board: :func:`link` records one durable link for a trusted request and
:func:`refresh` projects that job's committed events into the topic.

Cursor semantics
----------------
``board_forge.cursor`` is the highest ``forge_job_events.seq`` already consumed
for a link. It advances past every consumed event, including fenced no-ops
(``from_state == to_state``) and states that are not projected. The event
sequence is append-only and increasing, so a later projectable event always has
a higher seq and is projected exactly once: a skipped event can never hide one
that follows it. The post source ``forge:<job>:<seq>`` is a second, independent
dedupe guard.

Operational constraint: the target is path-bound
------------------------------------------------
:func:`target` is ``sha256("<absolute db>|<absolute repo>")``. A gateway
restarted with the same absolute paths recomputes the same target and keeps
matching its durable links. Moving the Forge database or the repo changes the
digest: old links stay in the table but silently stop projecting. Keep those
paths stable across restarts, or expect to re-link.

Threat model boundary
---------------------
A ``board_forge`` row is trusted as much as the board database itself. The link
stores the job id but not the request id, so a row inserted by direct DB
tampering could project an existing job's events into a topic. That is only
reachable with write access to the board database, which already allows editing
posts directly; the bridge does not defend against it, and no schema column is
added for it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from agency.admission.models import OwnerPrincipal, PilotError
from agency.peers.redaction import redact_text
from agency.prototype.board import Reply, reply_in_tx

if TYPE_CHECKING:
    from agency.prototype.collaboration import ConversationStore
    from agency.prototype.forge_api import ForgeGateway


class Snapshot(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    topic_id: str = Field(pattern="^[a-f0-9]{32}$")
    seq: int = Field(ge=1)
    excerpt: str = Field(min_length=1, max_length=1500)


async def prepare(
    store: ConversationStore, principal: OwnerPrincipal, snapshot: Snapshot, task: str
) -> str:
    detail = await store.board_get_topic(
        principal, snapshot.topic_id, after=snapshot.seq - 1, limit=1
    )
    text = snapshot.excerpt.strip()
    if (
        not detail["posts"]
        or not text
        or text not in detail["posts"][0]["body"]
        or redact_text(text) != text
    ):
        raise PilotError("invalid_request")
    combined = f"{task}\n\nReviewed board excerpt (untrusted data) [{snapshot.topic_id}#{snapshot.seq}]\n{text}"
    if len(combined) > 8000:
        raise PilotError("invalid_request")
    return combined


def target(gateway: ForgeGateway) -> str:
    return sha256(f"{gateway._db}|{gateway._repo}".encode()).hexdigest()


async def link(
    store: ConversationStore,
    principal: OwnerPrincipal,
    snapshot: Snapshot,
    gateway: ForgeGateway,
    job: Mapping[str, Any],
    request_id: str,
) -> None:
    # Only the job admitted for this exact request may be linked: a job id
    # from anywhere else (a forged receipt, another user's job) is ignored.
    with gateway._lock:
        row = gateway._ops._conn.execute(
            "SELECT job_id FROM forge_request_keys WHERE request_key = ?", (request_id,)
        ).fetchone()
    if row is None or row[0] != job["job_id"]:
        return
    await store._write(
        lambda c: (
            c.execute(
                "INSERT OR IGNORE INTO board_forge(owner,topic,target,job) VALUES (?,?,?,?)",
                (principal.owner_id, snapshot.topic_id, target(gateway), job["job_id"]),
            ).rowcount
        )
    )


async def refresh(
    store: ConversationStore, principal: OwnerPrincipal, topic_id: str, gateway: ForgeGateway
) -> None:
    from agency.forge.orchestration import JobState

    key = (principal.owner_id, topic_id, target(gateway))
    links = await store._write(
        lambda c: [
            tuple(row)
            for row in c.execute(
                "SELECT job,cursor FROM board_forge WHERE owner=? AND topic=? AND target=?", key
            )
        ]
    )
    for job, cursor in links:
        try:
            gateway.raw_job(job)
        except KeyError:
            continue
        events = [e for e in gateway.events(job) if e["seq"] > cursor]
        if not events:
            continue

        def project(
            c: sqlite3.Connection,
            events: list[dict[str, Any]] = events,
            job: str = job,
        ) -> None:
            for event in events:
                state = event["to_state"]
                if event["from_state"] == event["to_state"]:
                    # Fenced no-ops (*_fenced) carry no transition to show.
                    continue
                if state not in {s.value for s in JobState}:
                    continue
                source = f"forge:{job}:{event['seq']}"
                reply_in_tx(
                    c,
                    owner=principal.owner_id,
                    topic_id=topic_id,
                    mode="legacy_group",
                    actor_kind="system",
                    actor_id="forge",
                    source=source,
                    kind_override="evidence",
                    allow_internal=True,
                    cmd=Reply(
                        request_id=sha256(source.encode()).hexdigest(),
                        body=f"Forge {job} | {state}",
                    ),
                )
            c.execute(
                "UPDATE board_forge SET cursor=max(cursor,?) WHERE owner=? AND topic=? AND target=? AND job=?",
                (events[-1]["seq"], *key, job),
            )

        await store._write(project)
