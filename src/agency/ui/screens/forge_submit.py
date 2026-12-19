"""Submit a reviewed work order exactly once, then track the exact job (T09).

Rules:

* one immutable payload is bound to one request ID; any payload change
  requires a new review;
* submission needs an explicit confirmation that defaults to Cancel;
* repeated submission is disabled while one is pending - a rapid double
  Enter produces one job;
* an ambiguous response is resolved through the existing ledger before the
  same key is replayed, and only where the server supports it;
* the returned job ID must match the one the ledger holds for this request:
  queued job A can never supply B's receipt;
* code authorization is separate and off by default;
* only accepted fields are sent: never local paths, arbitrary commands,
  owner identities or invented contract hashes.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from agency.ui.screens.forge_draft import ForgeDraft

ACCEPTED_FIELDS: tuple[str, ...] = (
    "title",
    "goal",
    "scope",
    "acceptance",
    "tests",
    "non_goals",
    "repo_id",
    "contract_sha256",
)

_CONTRACT_SHA = re.compile(r"^[0-9a-f]{64}$")


class SubmitError(Exception):
    """A submission precondition failed; the draft is retained."""


class ChangedPayload(SubmitError):
    """The payload changed after review: a new review is required."""


class ReceiptMismatch(SubmitError):
    """The returned job does not match the ledger for this request."""


class AmbiguousSubmission(SubmitError):
    """The response was lost and the ledger cannot resolve it yet."""


class ForgeApi(Protocol):
    async def submit(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]: ...


class Ledger(Protocol):
    def find(self, request_id: str) -> tuple[str, str] | None:
        """(payload fingerprint, job id) already recorded for this request."""

    def owner_of(self, job_id: str) -> str | None:
        """The request ID a job is already bound to, if any."""

    def record(self, request_id: str, fingerprint: str, job_id: str) -> None: ...


@dataclass
class FakeLedger:
    rows: dict[str, tuple[str, str]] = field(default_factory=dict)

    def find(self, request_id: str) -> tuple[str, str] | None:
        return self.rows.get(request_id)

    def owner_of(self, job_id: str) -> str | None:
        return next((rid for rid, (_fp, jid) in self.rows.items() if jid == job_id), None)

    def record(self, request_id: str, fingerprint: str, job_id: str) -> None:
        self.rows[request_id] = (fingerprint, job_id)


@dataclass
class FakeForgeApi:
    """Idempotent server stand-in: one job per request ID, optional lost reply."""

    jobs: list[dict[str, Any]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    drop_response_once: bool = False

    async def submit(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(request_id)
        existing = next((j for j in self.jobs if j["request_id"] == request_id), None)
        if existing is None:
            existing = {
                "job_id": f"job-{len(self.jobs) + 1}",
                "request_id": request_id,
                "payload": dict(payload),
            }
            self.jobs.append(existing)
        if self.drop_response_once:
            self.drop_response_once = False
            raise TimeoutError("response lost after the server accepted")
        return {"job_id": existing["job_id"]}


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class ForgeSubmitter:
    """One reviewed draft -> one immutable payload -> one tracked job."""

    draft: ForgeDraft
    api: ForgeApi
    ledger: Ledger
    request_id: str
    project: str = ""
    effective_scope: str = ""
    test_paths: tuple[str, ...] = ()
    code_authorized: bool = False
    _payload: dict[str, Any] | None = field(default=None, repr=False)
    _fingerprint: str = field(default="", repr=False)
    _pending: bool = False
    _navigated: str = ""

    # -- review ---------------------------------------------------------- #
    def prepare(self) -> dict[str, Any]:
        """Build the immutable payload and the consequence summary to show."""
        if not self.draft.reviewed:
            raise SubmitError("the draft has no current review")
        preview = self.draft.preview()
        if preview is None:
            raise SubmitError("the draft is incomplete")
        if (
            "contract_sha256" in preview
            and preview["contract_sha256"]
            and not (_CONTRACT_SHA.fullmatch(preview["contract_sha256"]))
        ):
            raise SubmitError("contract_sha256 must be the server's 64-char digest")
        if not self.draft.repo_id:
            raise SubmitError("no server-authorized repository; the draft is retained")
        if self.draft.scope.strip().lower() == "code" and not self.code_authorized:
            raise SubmitError("code scope requires separate authorization (off by default)")
        payload = {name: preview[name] for name in ACCEPTED_FIELDS if name in preview}
        for forbidden in ("local_path", "command", "owner"):
            if forbidden in payload:
                raise SubmitError(f"{forbidden} is never sent")
        self._payload = payload
        self._fingerprint = _fingerprint(payload)
        return payload

    def consequences(self) -> dict[str, str]:
        return {
            "project": self.project or "server-selected",
            "effective_scope": self.effective_scope or self.draft.scope,
            "criteria": self.draft.acceptance,
            "test_paths": ", ".join(self.test_paths) or "none declared",
            "consequence": "queues one Forge job; no dispatch and no publication",
        }

    # -- submission ------------------------------------------------------ #
    async def submit(self, *, confirmed: bool = False) -> str:
        """Submit exactly once; ``confirmed`` defaults to Cancel."""
        if not confirmed:
            raise SubmitError("submission was not confirmed (default: Cancel)")
        if self._payload is None or _fingerprint(self._payload) != self._fingerprint:
            raise ChangedPayload("prepare the reviewed payload first")
        if _fingerprint(self._current_preview()) != self._fingerprint:
            raise ChangedPayload("the draft changed after review: review again")
        if self._pending:
            raise SubmitError("a submission is already pending")
        recorded = self.ledger.find(self.request_id)
        if recorded is not None and recorded[0] != self._fingerprint:
            raise ChangedPayload("this request ID is bound to a different payload")

        self._pending = True
        try:
            if recorded is not None:
                # A previous attempt already landed: recover it, never resubmit.
                self._navigated = recorded[1]
                return recorded[1]
            try:
                result = await self.api.submit(self.request_id, self._payload)
            except TimeoutError as exc:
                after = self.ledger.find(self.request_id)
                if after is None:
                    raise AmbiguousSubmission(
                        "the response was lost; the ledger has no job yet - retry the same request ID"
                    ) from exc
                self._navigated = after[1]
                return after[1]
            job_id = str(result.get("job_id") or "")
            if not job_id:
                raise AmbiguousSubmission("the server returned no job id")
            current = self.ledger.find(self.request_id)
            if current is not None and current[1] != job_id:
                raise ReceiptMismatch(
                    f"job {job_id} does not match the receipt {current[1]} for {self.request_id}"
                )
            owner = self.ledger.owner_of(job_id)
            if owner is not None and owner != self.request_id:
                raise ReceiptMismatch(
                    f"job {job_id} already belongs to {owner}; it cannot be {self.request_id}'s receipt"
                )
            self.ledger.record(self.request_id, self._fingerprint, job_id)
            self._navigated = job_id
            return job_id
        finally:
            self._pending = False

    def _current_preview(self) -> dict[str, Any]:
        preview = self.draft.preview() or {}
        return {name: preview[name] for name in ACCEPTED_FIELDS if name in preview}

    @property
    def tracked_job(self) -> str:
        """The exact job the UI navigates to after submission."""
        return self._navigated
