"""Owner controls over channel installations and routes (task 13, server slice).

The owner bearer is the only authority for these actions: pause or resume one
route, revoke one installation (its verified account bindings and every owned
route) and inspect the redacted state of the owner's own installations.

Scoping follows the channel ingress: the caller identity comes from the
verified bearer, never from the path or body; another owner's route or
installation is indistinguishable from an unknown one; and a control view
never contains raw provider coordinates, account keys or destinations.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agency.butler.server import create_app
from agency.butler.threads import ThreadStore
from agency.gateway.channel_controls import (
    inspect_installation,
    inspect_installations,
    pause_route,
    resume_route,
    revoke_installation,
)
from agency.gateway.channel_ingress import (
    InstallationCredential,
    InstallationRegistry,
    resolve_channel_route,
)
from agency.gateway.contract import AuthorizationError, GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)

SECRET = b"fixture-controls-secret"
OWNER_A = "o1.p1"
OWNER_B = "o2.p1"
UNKNOWN_OWNER = "o9.nobody"

OWNER_A_TOKEN = "owner-a-token-with-at-least-24-chars"
OWNER_B_TOKEN = "owner-b-token-with-at-least-24-chars"
READ_ONLY_TOKEN = "read-only-token-with-at-least-24-chars"
INSTALLATION_TOKEN = "installation-token-bot-a-0000000001"


@dataclass(frozen=True)
class _Env:
    store: GatewayStore
    threads: ThreadStore
    home: str
    office: str
    other: str


def _seed(store: GatewayStore, threads: ThreadStore) -> _Env:
    """Two owners in two organizations; botA exists twice under one name."""
    private_a = threads.create_workspace(OWNER_A, "Private")
    home = threads.create_thread(OWNER_A, private_a.id, "Home").id
    team_a = threads.create_workspace(OWNER_A, "Team")
    office = threads.create_thread(OWNER_A, team_a.id, "Office").id
    private_b = threads.create_workspace(OWNER_B, "Private")
    other = threads.create_thread(OWNER_B, private_b.id, "Other").id
    for org, workspace, owner, thread in (
        ("o1", "private", OWNER_A, home),
        ("o1", "team", OWNER_A, office),
        ("o2", "private", OWNER_B, other),
    ):
        register_workspace_thread(
            store, org=org, workspace=workspace, owner_id=owner, thread_id=thread
        )
    for org, owner, installation in (
        ("o1", OWNER_A, "botA"),
        ("o1", OWNER_A, "botB"),
        ("o2", OWNER_B, "botA"),
    ):
        store.bind_account(
            owner,
            "telegram",
            account_key(SECRET, org, "telegram", installation, "acct-42"),
            installation,
        )
        approve_account(
            store,
            SECRET,
            org=org,
            provider="telegram",
            installation=installation,
            account="acct-42",
            owner_id=owner,
            approved_by="operator",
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
                ),
                "routes": (
                    {
                        "org": "o1",
                        "provider": "telegram",
                        "installation": "botA",
                        "account": "acct-42",
                        "chat": "chat-42",
                        "topic": "root",
                        "profile": "home",
                        "owner": OWNER_A,
                        "thread": home,
                    },
                    {
                        "org": "o1",
                        "provider": "telegram",
                        "installation": "botB",
                        "account": "acct-42",
                        "chat": "chat-42",
                        "topic": "root",
                        "profile": "office",
                        "owner": OWNER_A,
                        "thread": office,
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
                        "id": "remote",
                        "tone": "professional",
                        "purpose": "Remote",
                        "workspace": "private",
                        "agents": ("research",),
                    },
                ),
                "routes": (
                    {
                        "org": "o2",
                        "provider": "telegram",
                        "installation": "botA",
                        "account": "acct-42",
                        "chat": "chat-42",
                        "topic": "root",
                        "profile": "remote",
                        "owner": OWNER_B,
                        "thread": other,
                    },
                ),
            }
        ),
        secret=SECRET,
        apply=True,
    )
    return _Env(store, threads, home, office, other)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[_Env]:
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    try:
        yield _seed(store, threads)
    finally:
        threads.close()
        store.close()


def _routes(env: _Env, owner: str = OWNER_A) -> dict[str, dict[str, Any]]:
    return {
        str(route["profile_id"]): route
        for installation in inspect_installations(env.store, owner_id=owner)
        for route in installation["routes"]
    }


def _resolve(env: _Env, installation: str = "botA", org: str = "o1") -> Any:
    return resolve_channel_route(
        env.store,
        SECRET,
        org=org,
        provider="telegram",
        installation=installation,
        account="acct-42",
        chat="chat-42",
        topic="root",
    )


# ------------------------------------------------------------------ #
# Inspection: owner-only and redacted
# ------------------------------------------------------------------ #


def test_inspect_lists_only_the_owners_redacted_installations(env: _Env) -> None:
    # The owner's automatic loopback self-binding is not a channel installation.
    env.store.bind_account(OWNER_A, "local", OWNER_A, "local")
    views = inspect_installations(env.store, owner_id=OWNER_A)
    assert [(view["org"], view["provider"], view["installation"]) for view in views] == [
        ("o1", "telegram", "botA"),
        ("o1", "telegram", "botB"),
    ]
    assert all(view["bound"] is True and view["active"] is True for view in views)
    home = next(
        route for view in views for route in view["routes"] if route["profile_id"] == "home"
    )
    assert home["state"] == "active"
    assert (home["tone"], home["purpose"], home["workspace"]) == ("warm", "Personal", "private")
    assert home["agents"] == ["research"]
    assert home["audience"] == "private"
    assert home["thread_id"] == env.home
    assert home["profile_version"] == 1

    # Another owner sees only their own installation; an unknown owner sees none.
    other = inspect_installations(env.store, owner_id=OWNER_B)
    assert [(view["org"], view["installation"]) for view in other] == [("o2", "botA")]
    assert inspect_installations(env.store, owner_id=UNKNOWN_OWNER) == []

    # Redaction: no raw provider account, account key or destination key.
    text = json.dumps(views)
    assert "acct-42" not in text
    for row in env.store.connection.execute(
        "SELECT destination FROM channel_destination_coordinates"
        " UNION ALL SELECT account_id FROM gateway_bindings"
    ):
        assert str(row[0]) not in text
    # The protected lookup still holds the raw coordinates: redaction is a view.
    coordinates = env.store.connection.execute(
        "SELECT account, chat, topic FROM channel_destination_coordinates"
    ).fetchall()
    assert {tuple(row) for row in coordinates} == {("acct-42", "chat-42", "root")}


def test_inspect_one_installation_is_owner_scoped(env: _Env) -> None:
    view = inspect_installation(
        env.store, owner_id=OWNER_A, provider="telegram", installation="botA"
    )
    assert view is not None and view["installation"] == "botA"
    assert (
        inspect_installation(env.store, owner_id=OWNER_B, provider="telegram", installation="botB")
        is None
    )
    assert (
        inspect_installation(env.store, owner_id=OWNER_A, provider="slack", installation="botA")
        is None
    )


# ------------------------------------------------------------------ #
# Pause / resume
# ------------------------------------------------------------------ #


def test_pause_and_resume_round_trip_stops_the_route(env: _Env) -> None:
    home = _routes(env)["home"]
    paused = pause_route(env.store, home["route_key"], owner_id=OWNER_A)
    assert paused["active"] is False
    assert paused["state"] == "paused"
    assert paused["generation"] == home["generation"] + 1

    # A paused route is denied by the ingress resolver before any write.
    with pytest.raises(AuthorizationError) as denied:
        _resolve(env)
    assert denied.value.code == "revoked"

    # Idempotent: a second pause changes nothing and bumps nothing.
    again = pause_route(env.store, home["route_key"], owner_id=OWNER_A)
    assert (again["active"], again["generation"]) == (False, paused["generation"])

    # Resume rechecks the installation, profile and thread, then re-enables.
    resumed = resume_route(env.store, SECRET, home["route_key"], owner_id=OWNER_A)
    assert resumed["active"] is True and resumed["state"] == "active"
    assert resumed["generation"] == paused["generation"] + 1
    assert _resolve(env).route_key == home["route_key"]
    # Already active: idempotent, no extra generation.
    assert (
        resume_route(env.store, SECRET, home["route_key"], owner_id=OWNER_A)["generation"]
        == (resumed["generation"])
    )


def test_pause_and_resume_never_reach_another_owner(env: _Env) -> None:
    home = _routes(env)["home"]
    unknown = "ch." + "0" * 64
    for owner in (OWNER_B, UNKNOWN_OWNER):
        for key in (home["route_key"], unknown):
            with pytest.raises(AuthorizationError) as pause:
                pause_route(env.store, key, owner_id=owner)
            assert pause.value.code == "not_found"
            with pytest.raises(AuthorizationError) as resume:
                resume_route(env.store, SECRET, key, owner_id=owner)
            assert resume.value.code == "not_found"
    # The foreign attempts changed nothing.
    assert _routes(env)["home"]["active"] is True
    assert _resolve(env).route_key == home["route_key"]


def test_resume_requires_a_live_installation_binding(env: _Env) -> None:
    home = _routes(env)["home"]
    pause_route(env.store, home["route_key"], owner_id=OWNER_A)
    revoke_installation(env.store, owner_id=OWNER_A, provider="telegram", installation="botA")

    with pytest.raises(AuthorizationError) as refused:
        resume_route(env.store, SECRET, home["route_key"], owner_id=OWNER_A)
    assert refused.value.code == "conflict"
    assert _routes(env)["home"]["active"] is False


def test_resume_rejects_a_wrong_secret(env: _Env) -> None:
    home = _routes(env)["home"]
    pause_route(env.store, home["route_key"], owner_id=OWNER_A)
    # The account key is derived with the ingress secret: a different secret
    # no longer resolves the verified principal, so resume stays refused.
    with pytest.raises(AuthorizationError) as refused:
        resume_route(env.store, b"another-secret", home["route_key"], owner_id=OWNER_A)
    assert refused.value.code == "conflict"
    assert _routes(env)["home"]["active"] is False


# ------------------------------------------------------------------ #
# Revoke one installation
# ------------------------------------------------------------------ #


def test_revoke_installation_disables_only_that_owner_and_installation(env: _Env) -> None:
    view = revoke_installation(
        env.store, owner_id=OWNER_A, provider="telegram", installation="botA"
    )
    assert view["active"] is False
    assert [route["state"] for route in view["routes"]] == ["revoked"]

    # Ingress is denied immediately: the verified principal no longer exists.
    with pytest.raises(AuthorizationError):
        _resolve(env)
    # The paused route is terminal through the owner controls too.
    with pytest.raises(AuthorizationError) as refused:
        resume_route(env.store, SECRET, view["routes"][0]["route_key"], owner_id=OWNER_A)
    assert refused.value.code == "conflict"

    # Same installation name under another owner/organization is untouched.
    other = inspect_installation(
        env.store, owner_id=OWNER_B, provider="telegram", installation="botA"
    )
    assert other is not None and other["active"] is True
    assert other["routes"][0]["active"] is True
    assert _resolve(env, org="o2").route_key == other["routes"][0]["route_key"]
    # The owner's second installation still works.
    assert _resolve(env, installation="botB").route_key == _routes(env)["office"]["route_key"]


def test_revoke_is_owner_scoped(env: _Env) -> None:
    for owner in (OWNER_B, UNKNOWN_OWNER):
        with pytest.raises(AuthorizationError) as refused:
            revoke_installation(env.store, owner_id=owner, provider="telegram", installation="botB")
        assert refused.value.code == "not_found"
    assert _routes(env)["office"]["active"] is True


def test_controls_survive_reopening_sqlite(tmp_path: Path) -> None:
    path = tmp_path / "gateway.db"
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(path))
    try:
        env = _seed(store, threads)
        home = _routes(env)["home"]
        pause_route(store, home["route_key"], owner_id=OWNER_A)
        revoke_installation(store, owner_id=OWNER_A, provider="telegram", installation="botB")
    finally:
        store.close()
    reopened = GatewayStore(str(path))
    try:
        views = {
            view["installation"]: view for view in inspect_installations(reopened, owner_id=OWNER_A)
        }
        assert views["botA"]["routes"][0]["active"] is False
        assert views["botA"]["routes"][0]["state"] == "paused"
        assert views["botB"]["active"] is False
        assert views["botB"]["routes"][0]["state"] == "revoked"
    finally:
        reopened.close()
        threads.close()


# ------------------------------------------------------------------ #
# HTTP bearer surface
# ------------------------------------------------------------------ #


@pytest.fixture
def http_env(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _Env]]:
    tokens = tmp_path / "tokens.json"
    tokens.write_text(
        json.dumps(
            [
                {"token": OWNER_A_TOKEN, "caller_id": OWNER_A, "role": "owner"},
                {"token": OWNER_B_TOKEN, "caller_id": OWNER_B, "role": "owner"},
                {"token": READ_ONLY_TOKEN, "caller_id": OWNER_A, "role": "human"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens))
    app = create_app()
    app.state.channel_secret = SECRET
    app.state.butler_gateway_store = env.store
    app.state.channel_installation_registry = InstallationRegistry(
        [
            (
                INSTALLATION_TOKEN,
                InstallationCredential(org="o1", provider="telegram", installation="botA"),
            )
        ]
    )
    yield TestClient(app), env


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_http_owner_drives_inspect_pause_resume_and_revoke(
    http_env: tuple[TestClient, _Env],
) -> None:
    client, _env = http_env
    headers = _auth(OWNER_A_TOKEN)

    listed = client.get("/v1/channel/installations", headers=headers)
    assert listed.status_code == 200, listed.text
    installations = listed.json()["installations"]
    assert [(row["provider"], row["installation"]) for row in installations] == [
        ("telegram", "botA"),
        ("telegram", "botB"),
    ]
    route = installations[0]["routes"][0]

    paused = client.post(f"/v1/channel/routes/{route['route_key']}/pause", headers=headers)
    assert paused.status_code == 200, paused.text
    assert paused.json()["route"]["active"] is False

    resumed = client.post(f"/v1/channel/routes/{route['route_key']}/resume", headers=headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["route"]["active"] is True

    revoked = client.post("/v1/channel/installations/telegram/botA/revoke", headers=headers)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["installation"]["active"] is False

    single = client.get("/v1/channel/installations/telegram/botA", headers=headers)
    assert single.status_code == 200, single.text
    assert single.json()["installation"]["active"] is False
    assert single.json()["installation"]["routes"][0]["state"] == "revoked"


def test_http_foreign_is_indistinguishable_from_unknown(
    http_env: tuple[TestClient, _Env],
) -> None:
    client, env = http_env
    headers = _auth(OWNER_B_TOKEN)
    foreign_route = _routes(env)["home"]["route_key"]

    def compare(foreign: Any, unknown: Any) -> None:
        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json() == unknown.json()

    compare(
        client.post(f"/v1/channel/routes/{foreign_route}/pause", headers=headers),
        client.post("/v1/channel/routes/ch." + "0" * 64 + "/pause", headers=headers),
    )
    compare(
        client.post("/v1/channel/installations/telegram/botB/revoke", headers=headers),
        client.post("/v1/channel/installations/telegram/botZ/revoke", headers=headers),
    )
    compare(
        client.get("/v1/channel/installations/telegram/botB", headers=headers),
        client.get("/v1/channel/installations/telegram/botZ", headers=headers),
    )
    # The foreign owner's resources are untouched.
    assert _routes(env)["office"]["active"] is True


def test_http_controls_require_the_owner_bearer(http_env: tuple[TestClient, _Env]) -> None:
    client, env = http_env
    key = _routes(env)["home"]["route_key"]
    assert client.get("/v1/channel/installations").status_code == 503
    bad = {"Authorization": "Bearer not-a-configured-token"}
    assert client.get("/v1/channel/installations", headers=bad).status_code == 401
    # A dedicated connector credential is never an owner control credential.
    connector = _auth(INSTALLATION_TOKEN)
    assert client.get("/v1/channel/installations", headers=connector).status_code == 401
    assert client.post(f"/v1/channel/routes/{key}/pause", headers=connector).status_code == 401
    # An owner bearer is not a connector credential on the ingress either.
    owner = _auth(OWNER_A_TOKEN)
    assert (
        client.post(
            "/v1/channel/requests",
            json={"account": "acct-42", "chat": "chat-42", "event_id": "evt-1", "text": "hello"},
            headers=owner,
        ).status_code
        == 401
    )


def test_http_mutations_need_the_admin_scope(http_env: tuple[TestClient, _Env]) -> None:
    client, env = http_env
    key = _routes(env)["home"]["route_key"]
    read_only = _auth(READ_ONLY_TOKEN)
    assert client.get("/v1/channel/installations", headers=read_only).status_code == 200
    assert client.post(f"/v1/channel/routes/{key}/pause", headers=read_only).status_code == 403
    assert (
        client.post("/v1/channel/installations/telegram/botA/revoke", headers=read_only).status_code
        == 403
    )
    assert _routes(env)["home"]["active"] is True
