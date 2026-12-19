"""Request receipts for the Butler view (T05).

Every admitted request keeps one durable record: its state, the ordered and
deduplicated event list, the task/agent attribution and the cancellation
intent. Rules enforced here:

* events are applied only for the current profile, in sequence order, once;
* a terminal state is final - a late terminal result is recorded, never
  re-opened;
* a cancel is explicit (target shown) and idempotent - a repeat sends no
  second cancel; after the server acknowledges intent the label is
  "Stop requested" until a final state arrives;
* switching panels or profiles never cancels work - it only stops applying
  foreign events;
* after a restart the recent-requests view is rebuilt from a snapshot,
  scoped to the authorized profile.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agency.ui.session import ProfileRef

TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
STOP_REQUESTED = "Stop requested"


@dataclass
class RequestView:
    """One durable request record."""

    request_id: str
    profile: ProfileRef
    state: str = "submitted"
    task_id: str | None = None
    agent_name: str | None = None
    cancel_requested: bool = False
    events: list[tuple[int, str, str]] = field(default_factory=list)  # seq, kind, text

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def label(self) -> str:
        if self.terminal:
            return self.state
        return STOP_REQUESTED if self.cancel_requested else self.state

    def snapshot(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "owner": self.profile.owner,
            "workspace": self.profile.workspace,
            "state": self.state,
            "task_id": self.task_id,
            "agent_name": self.agent_name,
            "cancel_requested": self.cancel_requested,
            "events": [list(event) for event in self.events],
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, object]) -> RequestView:
        events: list[tuple[int, str, str]] = []
        raw_events = data.get("events")
        if isinstance(raw_events, list):
            for event in raw_events:
                if isinstance(event, (list, tuple)) and len(event) == 3:
                    events.append((int(event[0]), str(event[1]), str(event[2])))
        task_id = data.get("task_id")
        agent_name = data.get("agent_name")
        return cls(
            request_id=str(data["request_id"]),
            profile=ProfileRef(owner=str(data["owner"]), workspace=str(data["workspace"])),
            state=str(data.get("state") or "submitted"),
            task_id=str(task_id) if task_id is not None else None,
            agent_name=str(agent_name) if agent_name is not None else None,
            cancel_requested=bool(data.get("cancel_requested")),
            events=events,
        )


class ReceiptBook:
    """Ordered, deduplicated receipts for the requests this session admitted."""

    def __init__(self, profile: ProfileRef | None = None) -> None:
        self.profile = profile
        self._requests: dict[str, RequestView] = {}
        self.cancel_calls: list[str] = []

    # -- scope ----------------------------------------------------------- #
    def set_profile(self, profile: ProfileRef | None) -> None:
        """Switch scope; outstanding work is never cancelled by a switch."""
        self.profile = profile

    def _visible(self, view: RequestView) -> bool:
        return self.profile is not None and view.profile == self.profile

    # -- admission and events -------------------------------------------- #
    def admit(self, request_id: str, *, profile: ProfileRef | None = None) -> RequestView:
        scope = profile or self.profile
        if scope is None:
            raise PermissionError("no authorized profile")
        view = self._requests.get(request_id)
        if view is None:
            view = RequestView(request_id=request_id, profile=scope)
            self._requests[request_id] = view
        return view

    def record_event(
        self,
        request_id: str,
        *,
        sequence: int,
        kind: str,
        text: str,
        task_id: str | None = None,
        agent_name: str | None = None,
    ) -> bool:
        """Apply one event once, in order and only inside the current scope."""
        view = self._requests.get(request_id)
        if view is None or not self._visible(view):
            return False
        if view.terminal:
            return False
        if view.events and sequence <= view.events[-1][0]:
            return False  # duplicate or out-of-order: dropped
        if task_id is not None:
            if view.task_id is not None and view.task_id != task_id:
                return False  # attribution never changes mid-request
            view.task_id = task_id
        if agent_name is not None:
            if view.agent_name is not None and view.agent_name != agent_name:
                return False
            view.agent_name = agent_name
        view.events.append((sequence, kind, text))
        if kind in TERMINAL_STATES:
            view.state = kind
        elif kind == "running":
            view.state = "running"
        return True

    def admit_lost(self, request_id: str) -> None:
        """Connection lost after admission: durable but unresolved."""
        view = self._requests.get(request_id)
        if view is not None and not view.terminal:
            view.state = "uncertain"

    # -- cancellation ----------------------------------------------------- #
    def confirm_cancel(self, request_id: str) -> str:
        """Show the precise target; the caller asks the user to confirm."""
        view = self._requests.get(request_id)
        if view is None or not self._visible(view):
            raise KeyError(request_id)
        target = view.task_id or "not dispatched yet"
        return f"Cancel {request_id} (task {target}, agent {view.agent_name or 'none'})?"

    def request_cancel(self, request_id: str, *, confirmed: bool = False) -> str:
        """Acknowledge intent once; the label stays 'Stop requested' until final."""
        if not confirmed:
            raise PermissionError("cancellation requires confirmation")
        view = self._requests.get(request_id)
        if view is None or not self._visible(view):
            raise KeyError(request_id)
        if view.terminal:
            return view.state
        if not view.cancel_requested:
            view.cancel_requested = True
            self.cancel_calls.append(request_id)
        return view.label

    def apply_cancel_receipt(self, request_id: str, *, state: str) -> bool:
        """A late terminal result for a cancelled request is recorded once."""
        view = self._requests.get(request_id)
        if view is None or view.terminal:
            return False
        if state in TERMINAL_STATES:
            view.state = state
            return True
        return False

    # -- views ------------------------------------------------------------ #
    def outstanding(self) -> list[RequestView]:
        return [v for v in self._requests.values() if self._visible(v) and not v.terminal]

    def recent(self, limit: int = 20) -> list[RequestView]:
        """Restart-recovery view: only the current profile's requests."""
        visible = [v for v in self._requests.values() if self._visible(v)]
        return visible[-limit:]

    def snapshot(self) -> list[dict[str, object]]:
        return [v.snapshot() for v in self._requests.values()]

    @classmethod
    def restore(cls, data: list[dict[str, object]], *, profile: ProfileRef | None) -> ReceiptBook:
        book = cls(profile)
        for row in data:
            view = RequestView.from_snapshot(row)
            book._requests[view.request_id] = view
        return book
