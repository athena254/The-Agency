"""Cross-channel handoff: explicit, owner-verified and identity-preserving.

Task 14 of the channels plan, offline: one admitted request's context moves
from channel A to channel B only when both routes are verified for the same
owner in one organization, the handoff is created explicitly, and the request
identity is preserved - no new request or task, no transcript merge and no
reply relayed back to the source channel. Fixtures only: no live provider
call is made or required.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agency.butler.threads import ThreadStore
from agency.gateway.channel_ingress import (
    ChannelRequestPayload,
    InstallationCredential,
    intake_channel_request,
)
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
    revoke_route,
)
from agency.gateway.project_shares import (
    HandoffGrant,
    create_handoff,
    deliver_handoff,
    read_handoff,
    revoke_handoff,
)

SECRET = b"fixture-secret"
OWNER = "o1.p1"
OTHER_OWNER = "o1.p2"
TELEGRAM_ACCOUNT = "42"
DISCORD_ACCOUNT = "77"
REQUEST_TEXT = "Project brief: the launch checklist is green; ship after review."


@dataclass
class _Env:
    store: GatewayStore
    threads: ThreadStore
    request_id: str
    telegram_route: str
    discord_route: str
    other_route: str
    foreign_route: str
    home_thread: str
    office_thread: str
    other_thread: str


def _seed_installation(
    store: GatewayStore, *, org: str, provider: str, installation: str, account: str, owner: str
) -> None:
    """Fixture-only verified installation: binding plus explicit account proof."""
    store.bind_account(
        owner, provider, account_key(SECRET, org, provider, installation, account), installation
    )
    approve_account(
        store,
        SECRET,
        org=org,
        provider=provider,
        installation=installation,
        account=account,
        owner_id=owner,
        approved_by="operator",
    )


def _route_key(store: GatewayStore, thread_id: str) -> str:
    row = store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE thread_id = ? AND active = 1", (thread_id,)
    ).fetchone()
    assert row is not None
    return str(row["route_key"])


def _configure(store: GatewayStore, threads: ThreadStore) -> _Env:
    """One owner on Telegram and Discord (org o1), a second owner, and org o2."""
    home = threads.create_thread(OWNER, threads.create_workspace(OWNER, "Private").id, "Home")
    office = threads.create_thread(OWNER, threads.create_workspace(OWNER, "Team").id, "Office")
    other = threads.create_thread(
        OTHER_OWNER, threads.create_workspace(OTHER_OWNER, "Other").id, "Other"
    )
    foreign = threads.create_thread(OWNER, threads.create_workspace(OWNER, "Foreign").id, "Foreign")
    register_workspace_thread(
        store, org="o1", workspace="private", owner_id=OWNER, thread_id=home.id
    )
    register_workspace_thread(
        store, org="o1", workspace="team", owner_id=OWNER, thread_id=office.id
    )
    register_workspace_thread(
        store, org="o1", workspace="other", owner_id=OTHER_OWNER, thread_id=other.id
    )
    register_workspace_thread(
        store, org="o2", workspace="foreign", owner_id=OWNER, thread_id=foreign.id
    )
    _seed_installation(
        store,
        org="o1",
        provider="telegram",
        installation="botA",
        account=TELEGRAM_ACCOUNT,
        owner=OWNER,
    )
    _seed_installation(
        store,
        org="o1",
        provider="discord",
        installation="botD",
        account=DISCORD_ACCOUNT,
        owner=OWNER,
    )
    _seed_installation(
        store, org="o1", provider="discord", installation="botX", account="99", owner=OTHER_OWNER
    )
    _seed_installation(
        store, org="o2", provider="discord", installation="botE", account="88", owner=OWNER
    )
    apply_channel_config(
        store,
        ChannelConfigSpec.model_validate(
            {
                "profiles": (
                    {
                        "id": "home",
                        "tone": "warm",
                        "purpose": "Personal",
                        "workspace": "private",
                        "agents": ("research",),
                    },
                    {
                        "id": "office",
                        "tone": "concise",
                        "purpose": "Work",
                        "workspace": "team",
                        "agents": ("research",),
                    },
                    {
                        "id": "other",
                        "tone": "professional",
                        "purpose": "Other",
                        "workspace": "other",
                        "agents": ("research",),
                    },
                ),
                "routes": (
                    {
                        "org": "o1",
                        "provider": "telegram",
                        "installation": "botA",
                        "account": TELEGRAM_ACCOUNT,
                        "chat": TELEGRAM_ACCOUNT,
                        "topic": "root",
                        "profile": "home",
                        "owner": OWNER,
                        "thread": home.id,
                    },
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": "botD",
                        "account": DISCORD_ACCOUNT,
                        "chat": DISCORD_ACCOUNT,
                        "topic": "root",
                        "profile": "office",
                        "owner": OWNER,
                        "thread": office.id,
                    },
                    {
                        "org": "o1",
                        "provider": "discord",
                        "installation": "botX",
                        "account": "99",
                        "chat": "99",
                        "topic": "root",
                        "profile": "other",
                        "owner": OTHER_OWNER,
                        "thread": other.id,
                    },
                ),
            }
        ),
        secret=SECRET,
        apply=True,
    )
    apply_channel_config(
        store,
        ChannelConfigSpec.model_validate(
            {
                "profiles": (
                    {
                        "id": "foreign",
                        "tone": "warm",
                        "purpose": "Foreign",
                        "workspace": "foreign",
                        "agents": ("research",),
                    },
                ),
                "routes": (
                    {
                        "org": "o2",
                        "provider": "discord",
                        "installation": "botE",
                        "account": "88",
                        "chat": "88",
                        "topic": "root",
                        "profile": "foreign",
                        "owner": OWNER,
                        "thread": foreign.id,
                    },
                ),
            }
        ),
        secret=SECRET,
        apply=True,
    )
    receipt = intake_channel_request(
        store,
        secret=SECRET,
        credential=InstallationCredential(org="o1", provider="telegram", installation="botA"),
        payload=ChannelRequestPayload(
            account=TELEGRAM_ACCOUNT,
            chat=TELEGRAM_ACCOUNT,
            topic="root",
            event_id="evt-14",
            text=REQUEST_TEXT,
        ),
    )
    return _Env(
        store=store,
        threads=threads,
        request_id=receipt.request_id,
        telegram_route=_route_key(store, home.id),
        discord_route=_route_key(store, office.id),
        other_route=_route_key(store, other.id),
        foreign_route=_route_key(store, foreign.id),
        home_thread=home.id,
        office_thread=office.id,
        other_thread=other.id,
    )


@pytest.fixture
def env(tmp_path: Path) -> Iterator[_Env]:
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    try:
        yield _configure(store, threads)
    finally:
        threads.close()
        store.close()


def _create(
    env: _Env, *, target: str | None = None, approver: str = OWNER, ttl_s: int = 900
) -> HandoffGrant:
    return create_handoff(
        env.store,
        SECRET,
        request_id=env.request_id,
        target_route_key=target or env.discord_route,
        approver=approver,
        ttl_s=ttl_s,
    )


def _grant_row(env: _Env, grant_id: str) -> Any:
    return env.store.connection.execute(
        "SELECT * FROM channel_handoffs WHERE grant_id = ?", (grant_id,)
    ).fetchone()


def _counts(store: GatewayStore) -> dict[str, int]:
    tables = [
        str(row["name"])
        for row in store.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return {
        table: int(store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in sorted(tables)
    }


# ------------------------------------------------------------------ #
# The explicit handoff itself
# ------------------------------------------------------------------ #


def test_explicit_handoff_preserves_request_identity_and_exact_excerpt(env: _Env) -> None:
    grant = _create(env)

    # The grant names the admitted request, its source snapshot and target.
    assert grant.request_id == env.request_id
    assert grant.excerpt == REQUEST_TEXT
    assert grant.source_route_key == env.telegram_route
    assert grant.target_route_key == env.discord_route
    assert grant.org == "o1"
    assert grant.project_id == "private"  # source profile workspace
    assert grant.approver == OWNER
    assert grant.delivered is False

    preview = read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    assert preview.grant.request_id == env.request_id
    assert preview.grant.excerpt == REQUEST_TEXT
    assert preview.target_profile_id == "office"
    assert preview.target_profile_version == 1
    assert preview.target_tone == "concise"
    assert preview.target_workspace == "team"
    assert preview.recallable is False

    delivery = deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    # Same request identity: the destination channel receives this request,
    # not a newly admitted task.
    assert delivery.request_id == env.request_id
    assert delivery.text == REQUEST_TEXT
    assert delivery.target_route_key == env.discord_route
    assert delivery.replayed is False
    destination = env.store.connection.execute(
        "SELECT destination FROM channel_routes WHERE route_key = ?", (env.discord_route,)
    ).fetchone()["destination"]
    assert delivery.target_destination == destination
    assert env.store.get_request(env.request_id) is not None  # still one request


def test_handoff_writes_nothing_but_its_own_grant(env: _Env) -> None:
    """No new task, no relayed event, no inbox row and no memory write."""
    events_before = env.store.events_since(env.request_id)
    messages_before = env.threads.list_messages(OWNER, env.home_thread)
    counts_before = _counts(env.store)

    grant = _create(env)
    deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)

    counts_after = _counts(env.store)
    changed = {
        table: (counts_before[table], counts_after[table])
        for table in counts_before
        if counts_before[table] != counts_after[table]
    }
    # Only the handoff grant is new: no gateway_requests (new task), no
    # gateway_events (reply relayed to the source), no inbox, no delivery ack.
    assert changed == {"channel_handoffs": (0, 1)}
    assert env.store.events_since(env.request_id) == events_before
    assert env.threads.list_messages(OWNER, env.home_thread) == messages_before


def test_delivery_is_idempotent(env: _Env) -> None:
    grant = _create(env)
    first = deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    second = deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)

    assert second.replayed is True
    assert second.delivered_at == first.delivered_at
    assert second.text == first.text
    assert second.target_destination == first.target_destination
    count = env.store.connection.execute("SELECT COUNT(*) FROM channel_handoffs").fetchone()[0]
    assert int(count) == 1


# ------------------------------------------------------------------ #
# Both routes verified for the same owner
# ------------------------------------------------------------------ #


def test_target_route_of_another_owner_is_denied(env: _Env) -> None:
    with pytest.raises(AuthorizationError) as denied:
        _create(env, target=env.other_route)
    assert denied.value.code == "not_found"
    assert _counts(env.store)["channel_handoffs"] == 0


def test_approver_must_be_the_request_owner(env: _Env) -> None:
    with pytest.raises(AuthorizationError) as denied:
        _create(env, approver=OTHER_OWNER)
    assert denied.value.code == "not_found"
    assert _counts(env.store)["channel_handoffs"] == 0


def test_cross_organization_target_is_denied(env: _Env) -> None:
    # Same owner id, verified route, but another organization.
    with pytest.raises(AuthorizationError) as denied:
        _create(env, target=env.foreign_route)
    assert denied.value.code == "not_found"
    assert _counts(env.store)["channel_handoffs"] == 0


def test_revoked_source_or_target_route_is_denied(env: _Env) -> None:
    revoked_target = _create(env, target=env.discord_route)
    assert revoke_route(env.store, env.discord_route) is True
    with pytest.raises(AuthorizationError) as denied:
        read_handoff(env.store, SECRET, grant_id=revoked_target.grant_id, owner_id=OWNER)
    assert denied.value.code == "revoked"

    env2 = env  # same fixture; the source route is still active
    assert revoke_route(env2.store, env2.telegram_route) is True
    with pytest.raises(AuthorizationError):
        _create(env2)


def test_unbound_installation_principal_is_denied(env: _Env) -> None:
    env.store.revoke_binding(
        "discord", account_key(SECRET, "o1", "discord", "botD", DISCORD_ACCOUNT), "botD"
    )
    with pytest.raises(AuthorizationError) as denied:
        _create(env)
    assert denied.value.code == "unbound_principal"
    assert _counts(env.store)["channel_handoffs"] == 0


def test_revoked_thread_grant_is_denied(env: _Env) -> None:
    env.store.revoke_thread_access(
        OWNER, env.office_thread, account_key(SECRET, "o1", "discord", "botD", DISCORD_ACCOUNT)
    )
    with pytest.raises(AuthorizationError) as denied:
        _create(env)
    assert denied.value.code == "thread_not_allowed"
    assert _counts(env.store)["channel_handoffs"] == 0


def test_grant_is_owner_scoped(env: _Env) -> None:
    grant = _create(env)
    for call in (
        lambda: read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OTHER_OWNER),
        lambda: deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OTHER_OWNER),
        lambda: revoke_handoff(env.store, grant_id=grant.grant_id, owner_id=OTHER_OWNER),
    ):
        with pytest.raises(AuthorizationError) as denied:
            call()
        assert denied.value.code == "not_found"


# ------------------------------------------------------------------ #
# Expiry, revocation and the unrecallable delivery
# ------------------------------------------------------------------ #


def test_expired_grant_is_denied(env: _Env) -> None:
    grant = _create(env, ttl_s=60)
    env.store.connection.execute(
        "UPDATE channel_handoffs SET expires_at = ? WHERE grant_id = ?",
        ("2000-01-01T00:00:00+00:00", grant.grant_id),
    )
    env.store.connection.commit()

    for call in (
        lambda: read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
        lambda: deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
    ):
        with pytest.raises(AuthorizationError) as denied:
            call()
        assert denied.value.code == "revoked"
    assert _grant_row(env, grant.grant_id)["delivered_at"] is None


def test_revocation_during_work_denies_and_is_durable(env: _Env) -> None:
    grant = _create(env)
    revoked = revoke_handoff(env.store, grant_id=grant.grant_id, owner_id=OWNER)
    assert revoked.revoked_at is not None
    assert revoked.delivered_at is None

    for call in (
        lambda: read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
        lambda: deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
    ):
        with pytest.raises(AuthorizationError) as denied:
            call()
        assert denied.value.code == "revoked"

    # Re-creating the same request/target never resurrects the revocation.
    again = _create(env)
    assert again.grant_id == grant.grant_id
    assert again.revoked_at is not None
    assert _grant_row(env, grant.grant_id)["delivered_at"] is None


def test_delivered_text_cannot_be_recalled(env: _Env) -> None:
    grant = _create(env)
    delivery = deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    assert delivery.replayed is False

    revoked = revoke_handoff(env.store, grant_id=grant.grant_id, owner_id=OWNER)
    # Revocation stops further reads but never erases what already left.
    assert revoked.delivered_at == delivery.delivered_at
    assert revoked.excerpt == REQUEST_TEXT
    with pytest.raises(AuthorizationError):
        read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    with pytest.raises(AuthorizationError):
        deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    row = _grant_row(env, grant.grant_id)
    assert row["delivered_at"] == delivery.delivered_at


def test_changed_source_after_approval_conflicts(env: _Env) -> None:
    grant = _create(env)
    env.store.connection.execute(
        "UPDATE gateway_requests SET fingerprint = ? WHERE request_id = ?",
        ("changed-source-version", env.request_id),
    )
    env.store.connection.commit()

    for call in (
        lambda: read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
        lambda: deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER),
    ):
        with pytest.raises(AuthorizationError) as denied:
            call()
        assert denied.value.code == "conflict"


# ------------------------------------------------------------------ #
# Privacy: only the explicit snapshot, never the thread around it
# ------------------------------------------------------------------ #


def test_private_source_notes_never_reach_the_destination_snapshot(env: _Env) -> None:
    private_note = "canary-private-thread-note"
    private_event = "canary-private-event-note"
    env.threads.append_message(OWNER, env.home_thread, "user", private_note)
    env.store.append_event(env.request_id, kind=EventKind.PROGRESS, text=private_event)
    events_before = env.store.events_since(env.request_id)

    grant = _create(env)
    preview = read_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)
    delivery = deliver_handoff(env.store, SECRET, grant_id=grant.grant_id, owner_id=OWNER)

    for text in (preview.grant.excerpt, delivery.text):
        assert private_note not in text
        assert private_event not in text
        assert text == REQUEST_TEXT  # the exact approved snapshot, no summary
    # Nothing was mirrored back into the source or into permanent recall.
    assert env.store.events_since(env.request_id) == events_before


def test_unknown_grant_and_invalid_arguments_are_rejected(env: _Env) -> None:
    with pytest.raises(AuthorizationError) as denied:
        read_handoff(env.store, SECRET, grant_id="ch.unknown", owner_id=OWNER)
    assert denied.value.code == "not_found"
    with pytest.raises(ValueError):
        _create(env, ttl_s=0)
    with pytest.raises(ValueError):
        create_handoff(
            env.store,
            b"",
            request_id=env.request_id,
            target_route_key=env.discord_route,
            approver=OWNER,
        )
