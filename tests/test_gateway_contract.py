"""Offline tests for the shared gateway contract (no network, no credentials)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from agency.gateway.contract import (
    AuthorizationError,
    EventKind,
    GatewayStore,
    render_events,
    status_link,
)


@pytest.fixture
def store(tmp_path) -> GatewayStore:
    gateway = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        yield gateway
    finally:
        gateway.close()


def test_binding_is_verified_scoped_and_revocable(store: GatewayStore) -> None:
    binding = store.bind_account("owner-1", "telegram", "12345", "private")
    assert binding.active is True
    assert store.resolve_principal("telegram", "12345", "private") == binding

    # A binding is scoped to the installation: another bot cannot use it.
    assert store.resolve_principal("telegram", "12345", "other-bot") is None
    assert store.revoke_binding("telegram", "12345", "private") is True
    assert store.resolve_principal("telegram", "12345", "private") is None
    assert store.revoke_binding("telegram", "12345", "private") is False


def test_rebinding_an_account_revokes_the_previous_owner(store: GatewayStore) -> None:
    first = store.bind_account("owner-1", "telegram", "12345", "private")
    second = store.bind_account("owner-2", "telegram", "12345", "private")
    assert first.owner_id == "owner-1"
    assert second.owner_id == "owner-2"
    assert store.resolve_principal("telegram", "12345", "private") == second


def test_thread_authorization_requires_membership_and_destination(store: GatewayStore) -> None:
    store.bind_account("owner-1", "telegram", "12345", "private")
    store.grant_thread_access("owner-1", "thread-1", "12345")
    store.allow_destination("owner-1", "thread-1", "telegram", "12345")

    common = {
        "owner_id": "owner-1",
        "thread_id": "thread-1",
        "principal_id": "12345",
        "platform": "telegram",
        "destination_id": "12345",
    }
    assert store.authorize_thread(**common) == "private"
    with pytest.raises(AuthorizationError) as write_denied:
        store.authorize_thread(**common, write=True)
    assert write_denied.value.code == "thread_not_allowed"

    with pytest.raises(AuthorizationError) as other_thread:
        store.authorize_thread(**{**common, "thread_id": "thread-secret"})
    assert other_thread.value.code == "thread_not_allowed"

    with pytest.raises(AuthorizationError) as other_destination:
        store.authorize_thread(**{**common, "destination_id": "999-group"})
    assert other_destination.value.code == "destination_not_allowed"


def test_group_member_cannot_read_owner_thread(store: GatewayStore) -> None:
    store.bind_account("owner-1", "telegram", "12345", "private")
    store.bind_account("member-1", "telegram", "999", "private")
    # The group member is admitted to exactly one shared thread.
    store.grant_thread_access("owner-1", "thread-1", "999")
    store.allow_destination("owner-1", "thread-1", "telegram", "999", audience="shared")
    assert (
        store.authorize_thread(
            owner_id="owner-1",
            thread_id="thread-1",
            principal_id="999",
            platform="telegram",
            destination_id="999",
        )
        == "shared"
    )
    # The owner's private thread is not reachable from the group destination.
    with pytest.raises(AuthorizationError) as denied:
        store.authorize_thread(
            owner_id="owner-1",
            thread_id="thread-secret",
            principal_id="999",
            platform="telegram",
            destination_id="999",
        )
    assert denied.value.code == "thread_not_allowed"


def test_admission_is_replay_safe_and_fingerprint_bound(store: GatewayStore) -> None:
    kwargs = {
        "request_id": "req-1",
        "fingerprint": "abc123",
        "owner_id": "owner-1",
        "platform": "local",
        "sender_id": "owner-1",
        "conversation_id": "local-owner",
        "thread_id": "thread-1",
        "destination_id": "local-owner",
    }
    record, replayed = store.admit_request(**kwargs)
    assert replayed is False
    assert record.state == "admitted"
    same, replayed = store.admit_request(**kwargs)
    assert replayed is True
    assert same == record
    with pytest.raises(AuthorizationError) as conflict:
        store.admit_request(**{**kwargs, "fingerprint": "different"})
    assert conflict.value.code == "conflict"
    assert status_link("req-1") == "gateway://request/req-1"


def test_two_organizations_with_repeated_local_ids_never_share_an_admission(
    store: GatewayStore,
) -> None:
    """Org B's identical local IDs can never read or replace org A's receipt."""
    org_a = {
        "request_id": "req-1",
        "fingerprint": "fp-a",
        "owner_id": "org-a.owner",
        "platform": "telegram",
        "sender_id": "user-1",
        "conversation_id": "chat-1",
        "thread_id": "thread-1",
        "destination_id": "dest-a",
        "installation_id": "bot-a",
    }
    org_b = {
        **org_a,
        "fingerprint": "fp-b",
        "owner_id": "org-b.owner",
        "destination_id": "dest-b",
        "installation_id": "bot-b",
    }
    record, replayed = store.admit_request(**org_a)
    assert replayed is False

    # The same local request, thread and sender IDs from another organization
    # are indistinguishable from an unknown request: no receipt, no oracle.
    with pytest.raises(AuthorizationError) as foreign:
        store.admit_request(**org_b)
    assert foreign.value.code == "not_found"

    # Org A's receipt is untouched: replay and its conflict check still work.
    same, replayed = store.admit_request(**org_a)
    assert replayed is True and same == record
    with pytest.raises(AuthorizationError) as conflict:
        store.admit_request(**{**org_a, "fingerprint": "fp-other"})
    assert conflict.value.code == "conflict"
    count = store.connection.execute("SELECT COUNT(*) FROM gateway_requests").fetchone()[0]
    assert count == 1


def test_forge_draft_mirror_is_owner_scoped(store: GatewayStore) -> None:
    """One request ID, one draft row: only its owner can load it back."""
    store.save_forge_draft("req-1", "org-a.owner", '{"decision":"a"}', 3)
    assert store.load_forge_draft("req-1", "org-a.owner") == ('{"decision":"a"}', 3)
    assert store.load_forge_draft("req-1", "org-b.owner") is None


def test_events_are_sequenced_resumable_and_publish_gated(store: GatewayStore) -> None:
    store.admit_request(
        request_id="req-1",
        fingerprint="fp",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local",
        thread_id="thread-1",
        destination_id="local",
    )
    ack = store.append_event("req-1", kind=EventKind.ACKNOWLEDGED, text="accepted")
    draft = store.append_event("req-1", kind=EventKind.DECISION_NEEDED, text="draft details")
    done = store.append_event("req-1", kind=EventKind.RESULT, text="completed", published=True)
    assert (ack.sequence, draft.sequence, done.sequence) == (1, 2, 3)
    assert [event.sequence for event in store.events_since("req-1", 1)] == [2, 3]
    assert [event.sequence for event in store.events_since("req-1", shared=True)] == [3]

    # A retry resumes from the last acknowledged event, not from zero.
    store.ack_delivery("req-1", "local", 1)
    assert store.last_acknowledged("req-1", "local") == 1
    assert [event.sequence for event in store.events_since("req-1", 1)] == [2, 3]
    assert store.publish_event("req-1", 2).published is True
    assert [event.sequence for event in store.events_since("req-1", shared=True)] == [2, 3]


def test_installation_identity_is_an_additive_migration(tmp_path) -> None:  # type: ignore[no-untyped-def]
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE gateway_requests ("
        " request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,"
        " owner_id TEXT NOT NULL, platform TEXT NOT NULL, sender_id TEXT NOT NULL,"
        " conversation_id TEXT NOT NULL, thread_id TEXT NOT NULL, destination TEXT NOT NULL,"
        " state TEXT NOT NULL, task_id TEXT, project_id TEXT NOT NULL DEFAULT '',"
        " cancel_requested INTEGER NOT NULL DEFAULT 0,"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO gateway_requests VALUES ('legacy-req','fp','owner-1','local','owner-1',"
        "'local','thread-1','local','admitted',NULL,'',0,'2026-01-01','2026-01-01')"
    )
    conn.commit()
    conn.close()

    store = GatewayStore(str(db_path))
    try:
        legacy = store.get_request("legacy-req")
        assert legacy is not None
        assert legacy.installation_id == ""  # old records are preserved unchanged

        common = {
            "request_id": "legacy-req",
            "fingerprint": "fp",
            "owner_id": "owner-1",
            "platform": "local",
            "sender_id": "owner-1",
            "conversation_id": "local",
            "thread_id": "thread-1",
            "destination_id": "local",
        }
        # An installation cannot claim a record with no verified installation.
        with pytest.raises(AuthorizationError) as ambiguous:
            store.admit_request(**common, installation_id="local")
        assert ambiguous.value.code == "not_found"

        # New records carry the installation and replay only inside it.
        fresh = {**common, "request_id": "req-new", "fingerprint": "fp-new"}
        record, replayed = store.admit_request(**fresh, installation_id="local")
        assert replayed is False
        assert record.installation_id == "local"
        same, replayed = store.admit_request(**fresh, installation_id="local")
        assert replayed is True
        assert same.request_id == "req-new"
        with pytest.raises(AuthorizationError):
            store.admit_request(**fresh, installation_id="bot-b")
    finally:
        store.close()


def test_render_events_is_bounded_and_has_no_hidden_trace(store: GatewayStore) -> None:
    store.admit_request(
        request_id="req-1",
        fingerprint="fp",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local",
        thread_id="thread-1",
        destination_id="local",
    )
    for index in range(30):
        store.append_event("req-1", kind=EventKind.PROGRESS, text=f"step {index}: " + "x" * 300)
    events = store.events_since("req-1")
    rendered = render_events(events, limit=5, max_chars=2000)
    assert rendered.count("[") == 5
    assert "traceback" not in rendered.lower()
    # Adapters can cap rendering without ever emitting a hidden trace.
    assert len(render_events(events, limit=5, max_chars=200)) <= 200
    with pytest.raises(ValueError):
        render_events(events, limit=100)


def test_private_result_event_keeps_full_bounded_text(store: GatewayStore) -> None:
    store.admit_request(
        request_id="req-full",
        fingerprint="fp",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local",
        thread_id="thread-1",
        destination_id="local",
    )
    text = "<html>" + "x" * 10_000 + "</html>"

    store.append_event(
        "req-full",
        kind=EventKind.RESULT,
        text=text,
        published=False,
        task_id="task-1",
        evidence_ids=("private-board-result",),
    )

    assert store.events_since("req-full")[0].text == text


def test_status_is_factual_and_keeps_structured_evidence(store: GatewayStore) -> None:
    store.admit_request(
        request_id="req-1",
        fingerprint="fp",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local",
        thread_id="thread-1",
        destination_id="local",
        project_id="project-1",
    )
    store.append_event("req-1", kind=EventKind.ACKNOWLEDGED, text="accepted", published=True)
    store.append_event(
        "req-1", kind=EventKind.DECISION_NEEDED, text="approve scope", evidence_ids=("ev-1",)
    )
    store.append_event("req-1", kind=EventKind.BLOCKED, text="tests failed", evidence_ids=("ev-2",))
    store.append_event(
        "req-1",
        kind=EventKind.RELEASE_RECEIPT,
        text="release r1",
        evidence_ids=("ev-3",),
        published=True,
    )
    store.append_event(
        "req-1",
        kind=EventKind.RESULT,
        text="done",
        published=True,
        evidence_ids=("ev-1", "ev-4"),
    )
    store.record_turn_metrics(
        "req-1", latency_s=1.25, route_agreement=True, repeated_submission=False
    )

    status = store.status("req-1")
    assert status["project_id"] == "project-1"
    assert status["thread_id"] == "thread-1"
    assert status["state"] == "admitted"
    assert status["last_verified_step"] == "done"
    assert status["decision_needed"] == "approve scope"
    assert status["evidence_ids"] == ["ev-1", "ev-2", "ev-3", "ev-4"]
    assert status["failures"] == ["tests failed"]
    assert status["release_receipts"] == [
        {"sequence": 4, "text": "release r1", "evidence_ids": ["ev-3"]}
    ]
    assert status["metrics"] == {
        "one_turn_latency_s": 1.25,
        "route_agreement": True,
        "repeated_submissions": 0,
    }
    store.record_turn_metrics("req-1", repeated_submission=True)
    metrics = store.status("req-1")["metrics"]
    assert metrics["repeated_submissions"] == 1
    assert metrics["one_turn_latency_s"] == 1.25


def test_late_completion_from_a_superseded_claim_is_fenced(store: GatewayStore) -> None:
    """A worker that outlives its lease can never overwrite the recovered row."""

    def admit(request_id: str) -> None:
        store.admit_request(
            request_id=request_id,
            fingerprint=f"fp-{request_id}",
            owner_id="owner-1",
            platform="local",
            sender_id="owner-1",
            conversation_id="local",
            thread_id="thread-1",
            destination_id="local",
        )

    admit("req-late")
    claimed = store.claim_request("req-late", lease_owner="worker-1", lease_seconds=60)
    assert claimed is not None and claimed.attempt == 1
    # Time passes with no renewal: the sweep finalizes the claim as uncertain.
    with store.transaction() as conn:
        conn.execute(
            "UPDATE gateway_requests SET lease_expires_at = ? WHERE request_id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), "req-late"),
        )
    assert store.recover_expired_lease("req-late") is True
    recovered = store.get_request("req-late")
    assert recovered is not None and recovered.state == "uncertain"

    # The worker wakes up and presents the claim it held: refused, never written.
    assert (
        store.settle_request(
            "req-late", state="completed", task_id="task-1", lease_owner="worker-1", attempt=1
        )
        is None
    )
    late = store.get_request("req-late")
    assert late is not None
    assert (late.state, late.task_id) == ("uncertain", None)
    fenced = [event for event in store.events_since("req-late") if event.kind is EventKind.FENCED]
    assert len(fenced) == 1

    # No unfenced writer may rewrite the recovered row either.
    assert (
        store.update_request("req-late", state="completed", task_id="task-1").state == "uncertain"
    )
    assert store.get_request("req-late").task_id is None

    # The owning worker's verdict still lands while its claim is live.
    admit("req-live")
    live = store.claim_request("req-live", lease_owner="worker-2", lease_seconds=60)
    assert live is not None
    settled = store.settle_request(
        "req-live",
        state="completed",
        task_id="task-2",
        lease_owner="worker-2",
        attempt=live.attempt,
    )
    assert settled is not None and settled.state == "completed"
    assert settled.task_id == "task-2"
    assert settled.lease_owner is None and settled.lease_expires_at is None
