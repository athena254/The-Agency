"""Dispatch, verification and decisions for the Forge view (T10).

The decision surface is deliberately narrow:

* dispatch runs only where authorization *and* deployment configuration
  permit it, and a queue-wide dispatch is labelled as such;
* job-specific actions exist only with verified backend support;
* a lost dispatch reply is reconciled before any further action;
* checks are shown per attempt, with the precise candidate and the approval
  binding they belong to;
* draft acceptance, code authority, job approval, merge and release stay
  distinct authorities - one never implies another;
* the approval view is read-only: it references the existing authorized
  decision surface and never approves, merges or ships itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field

AUTHORITIES: tuple[str, ...] = (
    "draft_acceptance",
    "code_authority",
    "job_approval",
    "merge",
    "release",
)


class DecisionError(Exception):
    """The action is not permitted in this state."""


@dataclass(frozen=True)
class Decision:
    """One authority granted to one approver for one candidate attempt."""

    authority: str
    approver: str = ""
    candidate: str = ""
    attempt: int | None = None
    expires_at: float | None = None

    def __post_init__(self) -> None:
        if self.authority not in AUTHORITIES:
            raise ValueError(f"unknown authority {self.authority!r}")


@dataclass
class JobState:
    """The exact job the decisions are about."""

    job_id: str
    owner: str
    candidate: str
    attempt: int
    checks: dict[int, list[tuple[str, str]]] = field(default_factory=dict)  # attempt -> checks


@dataclass
class DispatchState:
    request_id: str
    scope: str  # "queue-wide" or "job"
    job_id: str = ""
    state: str = "pending"  # pending | lost | reconciled


@dataclass
class Decisions:
    """Read-only approval view plus the guarded dispatch actions."""

    job: JobState
    approvals: dict[str, Decision] = field(default_factory=dict)
    dispatch_log: dict[str, DispatchState] = field(default_factory=dict)
    now: float = 0.0
    backend_supports_job_actions: bool = False

    # -- verification ---------------------------------------------------- #
    def verify_approval(
        self, authority: str, *, owner: str, candidate: str, attempt: int | None
    ) -> tuple[bool, str]:
        """Check one approval against the exact job; never transfers an attempt."""
        approval = self.approvals.get(authority)
        if approval is None:
            return False, "missing_approval"
        if approval.approver != owner:
            return False, "wrong_owner"
        if approval.expires_at is not None and self.now >= approval.expires_at:
            return False, "expired_authority"
        if approval.candidate != candidate:
            return False, "changed_candidate"
        if approval.attempt is not None and attempt is not None and approval.attempt != attempt:
            return False, "stale_evidence_for_attempt"
        return True, ""

    def checks_by_attempt(self) -> dict[int, tuple[str, ...]]:
        return {
            attempt: tuple(f"{name}={outcome or 'Not run'}" for name, outcome in checks)
            for attempt, checks in sorted(self.job.checks.items())
        }

    def candidate_summary(self) -> str:
        return f"{self.job.candidate} attempt {self.job.attempt}"

    # -- approval view --------------------------------------------------- #
    def open_approval(self) -> dict[str, str]:
        """Read-only: references the authorized surface; never decides."""
        return {
            "job": self.job.job_id,
            "candidate": self.candidate_summary(),
            "authorities": ", ".join(
                f"{name}={'granted' if name in self.approvals else 'not granted'}"
                for name in AUTHORITIES
            ),
            "decide_at": "the existing authorized decision surface",
            "shipping": "terminal shipping is not part of this release",
        }

    # -- dispatch -------------------------------------------------------- #
    def can_dispatch(self, *, authorized: bool, configured: bool) -> tuple[bool, str]:
        if not authorized:
            return False, "dispatch is not authorized for this caller"
        if not configured:
            return False, "the deployment configuration is incomplete"
        return True, ""

    def request_dispatch(
        self,
        *,
        request_id: str,
        scope: str,
        job_id: str = "",
        authorized: bool,
        configured: bool,
        confirmed: bool = False,
    ) -> str:
        """Dispatch once; the default is Cancel and a lost reply blocks more."""
        ok, reason = self.can_dispatch(authorized=authorized, configured=configured)
        if not ok:
            raise DecisionError(reason)
        if not confirmed:
            raise DecisionError("dispatch was not confirmed (default: Cancel)")
        unresolved = [d for d in self.dispatch_log.values() if d.state != "reconciled"]
        if unresolved:
            raise DecisionError(
                f"reconcile dispatch {unresolved[0].request_id} before any further action"
            )
        if scope == "job":
            if not job_id:
                raise DecisionError("a job-specific dispatch needs a job id")
            if job_id != self.job.job_id:
                raise DecisionError("job-specific dispatch is limited to the selected job")
            if not self.backend_supports_job_actions:
                raise DecisionError("the backend has no verified job-specific dispatch")
        elif scope != "queue-wide":
            raise DecisionError("dispatch scope must be queue-wide or job")
        if request_id in self.dispatch_log:
            raise DecisionError("this dispatch request already exists")
        self.dispatch_log[request_id] = DispatchState(
            request_id=request_id, scope=scope, job_id=job_id
        )
        return self._label(self.dispatch_log[request_id])

    @staticmethod
    def _label(dispatch: DispatchState) -> str:
        target = "the whole queue" if dispatch.scope == "queue-wide" else f"job {dispatch.job_id}"
        return f"Dispatch requested for {target} (queue-wide is explicit)."

    def note_lost_reply(self, request_id: str) -> None:
        dispatch = self.dispatch_log.get(request_id)
        if dispatch is None:
            raise DecisionError("unknown dispatch request")
        dispatch.state = "lost"

    def reconcile(self, request_id: str, *, job_id: str | None) -> str:
        """Resolve a lost reply through the ledger; a missing receipt stays lost."""
        dispatch = self.dispatch_log.get(request_id)
        if dispatch is None:
            raise DecisionError("unknown dispatch request")
        if job_id is None:
            raise DecisionError("no receipt found; the dispatch stays unresolved")
        if dispatch.job_id and dispatch.job_id != job_id:
            raise DecisionError("the receipt names a different job")
        dispatch.job_id = job_id
        dispatch.state = "reconciled"
        return f"Dispatch {request_id} reconciled to job {job_id}."
