"""Read-only Forge client for the unified TUI (T07).

Every read goes through a narrow, authorized source. When no authorized read
is available the view is *Unavailable* - never empty, never a guess.

Field vocabulary is strict and separate:

* ``Not run`` - the check exists but was never executed;
* ``Unknown`` - the record does not carry the fact (worker, capacity, stage);
* ``Unavailable`` - the service does not expose it to this caller.

A PASS check is never a release badge: release stays unauthorized until an
independent release gate says otherwise.

No method here writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from agency.ui.session import ProfileRef

NOT_RUN = "Not run"
UNKNOWN = "Unknown"
UNAVAILABLE = "Unavailable"
RELEASE_NOT_AUTHORIZED = "Release not authorized"


class ForgeUnavailable(Exception):
    """No authorized read is available for this caller."""


@dataclass(frozen=True)
class CheckResult:
    name: str
    outcome: str  # pass | fail | error | "" (never ran)

    @property
    def label(self) -> str:
        return {"pass": "pass", "fail": "fail", "error": "error"}.get(self.outcome, NOT_RUN)


@dataclass(frozen=True)
class EvidenceRef:
    evidence_id: str
    kind: str
    revoked: bool = False

    @property
    def label(self) -> str:
        return f"{self.evidence_id} ({self.kind}, {'revoked' if self.revoked else 'valid'})"


@dataclass(frozen=True)
class ForgeEvent:
    sequence: int
    kind: str
    text: str


@dataclass
class JobSummary:
    job_id: str
    title: str = ""
    state: str = ""
    stage: str = ""
    attempt: int | None = None
    candidate: str = ""
    worker: str = ""
    capacity: str = ""
    updated_at: str = ""
    approval: str = ""
    delivery: str = ""
    checks: tuple[CheckResult, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()

    @property
    def needs_attention(self) -> bool:
        return self.state in ("blocked", "failed", "uncertain") or any(
            c.outcome in ("fail", "error") for c in self.checks
        )


class ForgeSource(Protocol):
    """The narrowly exposed read surface (implemented by the fake in tests)."""

    def list_jobs(self, profile: ProfileRef, limit: int) -> list[dict[str, Any]] | None: ...

    def get_job(self, profile: ProfileRef, job_id: str) -> dict[str, Any] | None: ...

    def events(
        self, profile: ProfileRef, job_id: str, after: int, limit: int
    ) -> tuple[list[dict[str, Any]], int] | None: ...


class ForgeClient:
    """Authorized reads only; an absent source means the view is unavailable."""

    def __init__(self, source: ForgeSource | None, profile: ProfileRef | None) -> None:
        self._source = source
        self._profile = profile

    @property
    def available(self) -> bool:
        return self._source is not None and self._profile is not None

    def _require(self) -> tuple[ForgeSource, ProfileRef]:
        if not self.available:
            raise ForgeUnavailable("no authorized Forge read for this caller")
        return self._source, self._profile  # type: ignore[return-value]

    def queue(self, limit: int = 20) -> list[JobSummary]:
        source, profile = self._require()
        rows = source.list_jobs(profile, limit)
        if rows is None:
            raise ForgeUnavailable("Forge queue is not exposed")
        return [_job_from_row(row) for row in rows]

    def job(self, job_id: str) -> JobSummary | None:
        source, profile = self._require()
        row = source.get_job(profile, job_id)
        return _job_from_row(row) if row is not None else None

    def history(
        self, job_id: str, *, after: int = 0, limit: int = 50
    ) -> tuple[list[ForgeEvent], int]:
        """One page of events plus the total count (for a partial-coverage flag)."""
        source, profile = self._require()
        window = source.events(profile, job_id, after, limit)
        if window is None:
            raise ForgeUnavailable("Forge event history is not exposed")
        rows, total = window
        events = [
            ForgeEvent(sequence=int(r["sequence"]), kind=str(r["kind"]), text=str(r["text"]))
            for r in sorted(rows, key=lambda r: int(r["sequence"]))
        ]
        return events, total


def _job_from_row(row: dict[str, Any]) -> JobSummary:
    checks = tuple(
        CheckResult(name=str(c.get("name") or ""), outcome=str(c.get("outcome") or ""))
        for c in row.get("checks") or ()
    )
    evidence = tuple(
        EvidenceRef(
            evidence_id=str(e.get("evidence_id") or ""),
            kind=str(e.get("kind") or ""),
            revoked=bool(e.get("revoked")),
        )
        for e in row.get("evidence") or ()
    )
    attempt = row.get("attempt")
    return JobSummary(
        job_id=str(row.get("job_id") or ""),
        title=str(row.get("title") or ""),
        state=str(row.get("state") or ""),
        stage=str(row.get("stage") or ""),
        attempt=int(attempt) if attempt is not None else None,
        candidate=str(row.get("candidate") or ""),
        worker=str(row.get("worker") or ""),
        capacity=str(row.get("capacity") or ""),
        updated_at=str(row.get("updated_at") or ""),
        approval=str(row.get("approval") or ""),
        delivery=str(row.get("delivery") or ""),
        checks=checks,
        evidence=evidence,
    )


def project(job: JobSummary | None) -> dict[str, str]:
    """One honest projection shared by the web API and the terminal."""
    if job is None:
        return {
            "job": UNAVAILABLE,
            "state": UNAVAILABLE,
            "stage": UNAVAILABLE,
            "attempt": UNAVAILABLE,
            "candidate": UNAVAILABLE,
            "worker": UNAVAILABLE,
            "capacity": UNAVAILABLE,
            "checks": UNAVAILABLE,
            "evidence": UNAVAILABLE,
            "approval": UNAVAILABLE,
            "delivery": UNAVAILABLE,
            "updated": UNAVAILABLE,
            "release": RELEASE_NOT_AUTHORIZED,
        }
    evidence = "; ".join(e.label for e in job.evidence) or UNAVAILABLE
    return {
        "job": job.job_id,
        "state": job.state or UNAVAILABLE,
        "stage": job.stage or UNKNOWN,
        "attempt": str(job.attempt) if job.attempt is not None else UNKNOWN,
        "candidate": job.candidate or UNKNOWN,
        "worker": job.worker or UNKNOWN,
        "capacity": job.capacity or UNKNOWN,
        "checks": "; ".join(f"{c.name}={c.label}" for c in job.checks) or NOT_RUN,
        "evidence": evidence,
        "approval": job.approval or UNAVAILABLE,
        "delivery": job.delivery or UNAVAILABLE,
        "updated": job.updated_at or UNKNOWN,
        # Even with every check passing, release needs its own authorization.
        "release": RELEASE_NOT_AUTHORIZED,
    }


def render_terminal(fields: dict[str, str]) -> str:
    return "\n".join(f"{key}: {value}" for key, value in fields.items())


def to_web(fields: dict[str, str]) -> dict[str, Any]:
    return {"fields": [{"name": key, "value": value} for key, value in fields.items()]}


@dataclass
class ForgeScreen:
    """Forge view model: selection fencing, paged history, bounded logs."""

    client: ForgeClient
    generation: int = 0
    selected: str = ""
    job: JobSummary | None = None
    events: list[ForgeEvent] = field(default_factory=list)
    history_partial: bool = False
    log_lines: list[str] = field(default_factory=list)

    async def select(self, job_id: str, *, lookup: Any = None) -> bool:
        """Select a job; a stale response for an older selection is dropped."""
        import inspect

        self.generation += 1
        generation = self.generation
        self.selected = job_id
        job = (lookup or self.client.job)(job_id)
        if inspect.isawaitable(job):
            job = await job
        if generation != self.generation:
            return False  # a newer selection already owns the screen
        self.job = job
        self.events = []
        self.history_partial = False
        return True

    def load_history(self, *, limit: int = 50) -> None:
        after = self.events[-1].sequence if self.events else 0
        new_events, total = self.client.history(self.selected, after=after, limit=limit)
        known = {e.sequence for e in self.events}
        self.events.extend(e for e in new_events if e.sequence not in known)
        self.history_partial = len(self.events) < total

    def append_log(self, text: str, *, max_lines: int = 100) -> None:
        self.log_lines = [*self.log_lines, *text.splitlines()][-max_lines:]

    def projection(self) -> dict[str, str]:
        return project(self.job)
