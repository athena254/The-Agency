"""Operator-only channel profiles: strict offline config, atomic apply."""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from agency.gateway.contract import GatewayStore
from agency.gateway.profiles import (
    ChannelConfigError,
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    list_redacted,
    register_workspace_thread,
    revoke_route,
    validate_channel_config,
)

SECRET = b"fixture-secret"

# The plan's operator-only fixture (docs/plans/2026-12-16-one-butler-many-channels.md),
# synthetic IDs only, kept byte-for-byte as data.
PLAN_EXAMPLE = {
    "profiles": [
        {
            "id": "home",
            "tone": "warm",
            "purpose": "Personal",
            "workspace": "private",
            "agents": ["research"],
        },
        {
            "id": "office",
            "tone": "concise",
            "purpose": "Work",
            "workspace": "team",
            "agents": ["research"],
        },
    ],
    "routes": [
        {
            "org": "o1",
            "provider": "telegram",
            "installation": "botA",
            "account": "42",
            "chat": "42",
            "topic": "root",
            "profile": "home",
            "owner": "o1.p1",
            "thread": "th1",
        },
        {
            "org": "o1",
            "provider": "telegram",
            "installation": "botB",
            "account": "42",
            "chat": "42",
            "topic": "root",
            "profile": "office",
            "owner": "o1.p1",
            "thread": "th2",
        },
    ],
}


@pytest.fixture
def store(tmp_path: Path) -> Iterator[GatewayStore]:
    gateway = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        yield gateway
    finally:
        gateway.close()


def _seed_verified(store: GatewayStore) -> None:
    """Seed the installation registry and account proof directly (fixtures only)."""
    for workspace, thread in (("private", "th1"), ("team", "th2")):
        register_workspace_thread(
            store, org="o1", workspace=workspace, owner_id="o1.p1", thread_id=thread
        )
    for installation in ("botA", "botB"):
        store.bind_account(
            "o1.p1",
            "telegram",
            account_key(SECRET, "o1", "telegram", installation, "42"),
            installation,
        )
        approve_account(
            store,
            SECRET,
            org="o1",
            provider="telegram",
            installation=installation,
            account="42",
            owner_id="o1.p1",
            approved_by="operator",
        )


def _variant(section: str | None, index: int, field: str, value: object) -> dict:
    """The plan fixture with one field changed (synthetic IDs only)."""
    data = copy.deepcopy(PLAN_EXAMPLE)
    target = data if section is None else data[section][index]
    target[field] = value
    return data


def test_plan_example_fixture_validates(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
    assert validate_channel_config(store, config, secret=SECRET) == []

    # Strict models: extra fields forbidden, tone restricted to the presets,
    # known providers only, nonempty approved agents.
    def rejected(mutation: dict) -> None:
        with pytest.raises(ValidationError):
            ChannelConfigSpec.model_validate_json(json.dumps(mutation))

    rejected(_variant(None, 0, "audience", "shared"))
    rejected(_variant("profiles", 0, "destination", "raw-chat"))
    rejected(_variant("routes", 0, "owner_override", "o1.p2"))
    rejected(_variant("profiles", 0, "tone", "loud"))
    rejected(_variant("routes", 0, "provider", "carrier-pigeon"))
    rejected(_variant("profiles", 0, "agents", []))


def _count(store: GatewayStore, table: str) -> int:
    row = store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    return int(row[0])


def test_dry_run_is_the_default(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))

    preview = apply_channel_config(store, config, secret=SECRET)
    assert preview.dry_run is True
    for table in (
        "channel_profiles",
        "channel_routes",
        "channel_destination_coordinates",
    ):
        assert _count(store, table) == 0

    applied = apply_channel_config(store, config, secret=SECRET, apply=True)
    assert applied.dry_run is False
    assert _count(store, "channel_profiles") == 2
    assert _count(store, "channel_routes") == 2
    assert _count(store, "channel_destination_coordinates") == 2


def test_apply_requires_verified_registry_and_account_proof(store: GatewayStore) -> None:
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))

    # Nothing seeded: no verified installation registry and no account proof.
    with pytest.raises(ChannelConfigError) as missing:
        apply_channel_config(store, config, secret=SECRET, apply=True)
    joined = " ".join(missing.value.errors)
    assert "is not verified" in joined
    assert "is not approved" in joined
    assert _count(store, "channel_routes") == 0

    # A verified binding alone is not account approval.
    for workspace, thread in (("private", "th1"), ("team", "th2")):
        register_workspace_thread(
            store, org="o1", workspace=workspace, owner_id="o1.p1", thread_id=thread
        )
    for installation in ("botA", "botB"):
        store.bind_account(
            "o1.p1",
            "telegram",
            account_key(SECRET, "o1", "telegram", installation, "42"),
            installation,
        )
    with pytest.raises(ChannelConfigError) as unapproved:
        apply_channel_config(store, config, secret=SECRET, apply=True)
    assert len(unapproved.value.errors) == 2
    assert all("is not approved" in error for error in unapproved.value.errors)
    assert _count(store, "channel_routes") == 0

    # Explicit operator approval completes the precondition.
    for installation in ("botA", "botB"):
        approve_account(
            store,
            SECRET,
            org="o1",
            provider="telegram",
            installation=installation,
            account="42",
            owner_id="o1.p1",
            approved_by="operator",
        )
    assert apply_channel_config(store, config, secret=SECRET, apply=True).dry_run is False
    assert _count(store, "channel_routes") == 2


_CHANNEL_TABLES = (
    "channel_profiles",
    "channel_routes",
    "channel_destination_coordinates",
)


def test_invalid_second_row_leaves_zero_writes(
    store: GatewayStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_verified(store)

    # Second row is invalid (th2 is not an office-workspace thread): the first
    # valid row must not be written either.
    data = copy.deepcopy(PLAN_EXAMPLE)
    data["profiles"][1]["workspace"] = "elsewhere"
    config = ChannelConfigSpec.model_validate_json(json.dumps(data))
    with pytest.raises(ChannelConfigError) as invalid:
        apply_channel_config(store, config, secret=SECRET, apply=True)
    assert any("not an owned thread" in error for error in invalid.value.errors)
    for table in _CHANNEL_TABLES:
        assert _count(store, table) == 0

    # A write failure on the second row rolls back the profile rows and the
    # first route as well (one transaction, not per-row commits).
    calls = {"count": 0}
    real_bind = GatewayStore.bind_account

    def flaky_bind(self: GatewayStore, *args: object, **kwargs: object) -> object:
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("injected failure on the second row")
        return real_bind(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(GatewayStore, "bind_account", flaky_bind)
    good = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
    with pytest.raises(RuntimeError):
        apply_channel_config(store, good, secret=SECRET, apply=True)
    for table in _CHANNEL_TABLES:
        assert _count(store, table) == 0
    assert store.connection.execute("SELECT COUNT(*) FROM gateway_thread_access").fetchone()[0] == 0


def test_repeated_apply_preserves_the_thread(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))

    first = apply_channel_config(store, config, secret=SECRET, apply=True)
    second = apply_channel_config(store, config, secret=SECRET, apply=True)

    assert first.threads == second.threads
    assert sorted(first.threads.values()) == ["th1", "th2"]
    threads = {
        row["thread_id"] for row in store.connection.execute("SELECT thread_id FROM channel_routes")
    }
    assert threads == {"th1", "th2"}
    assert _count(store, "channel_routes") == 2
    # An unchanged re-apply adds no profile version either.
    assert _count(store, "channel_profiles") == 2


def test_tone_edit_increments_version(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
    apply_channel_config(store, config, secret=SECRET, apply=True)

    edited = _variant("profiles", 0, "tone", "playful")
    apply_channel_config(
        store, ChannelConfigSpec.model_validate_json(json.dumps(edited)), secret=SECRET, apply=True
    )

    rows = store.connection.execute(
        "SELECT version, tone FROM channel_profiles"
        " WHERE org = 'o1' AND id = 'home' ORDER BY version"
    ).fetchall()
    assert [(int(row["version"]), row["tone"]) for row in rows] == [(1, "warm"), (2, "playful")]
    route = store.connection.execute(
        "SELECT version, generation FROM channel_routes WHERE profile_id = 'home'"
    ).fetchone()
    # The version changed, so the route generation bumps (pending delivery is stale).
    assert (int(route["version"]), int(route["generation"])) == (2, 2)
    # The old version is preserved; the other profile is untouched.
    assert _count(store, "channel_profiles") == 3


def test_foreign_workspace_fails(store: GatewayStore) -> None:
    _seed_verified(store)
    # th1 is registered only in the private workspace, not in team.
    data = _variant("profiles", 0, "workspace", "team")
    config = ChannelConfigSpec.model_validate_json(json.dumps(data))
    assert validate_channel_config(store, config, secret=SECRET) == [
        "thread th1 is not an owned thread in workspace team"
    ]
    with pytest.raises(ChannelConfigError):
        apply_channel_config(store, config, secret=SECRET, apply=True)
    assert _count(store, "channel_routes") == 0


def test_revocation_survives_reopening_sqlite(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
    applied = apply_channel_config(store, config, secret=SECRET, apply=True)
    key = applied.route_keys[0]

    assert revoke_route(store, key) is True
    assert revoke_route(store, key) is False  # already inactive, nothing to do

    path = store.db_path
    store.close()
    reopened = GatewayStore(path)
    try:
        row = reopened.connection.execute(
            "SELECT active, generation FROM channel_routes WHERE route_key = ?", (key,)
        ).fetchone()
        assert int(row["active"]) == 0
        assert int(row["generation"]) == 2  # one write, one revocation
        other = reopened.connection.execute(
            "SELECT COUNT(*) FROM channel_routes WHERE active = 1"
        ).fetchone()
        assert int(other[0]) == 1  # only the untouched route stays active
    finally:
        reopened.close()


def test_duplicate_routes_in_one_import_are_rejected(store: GatewayStore) -> None:
    _seed_verified(store)
    data = copy.deepcopy(PLAN_EXAMPLE)
    data["routes"].append(copy.deepcopy(data["routes"][0]))  # same provider conversation
    config = ChannelConfigSpec.model_validate_json(json.dumps(data))

    errors = validate_channel_config(store, config, secret=SECRET)
    assert len(errors) == 1
    assert "duplicate route" in errors[0]
    with pytest.raises(ChannelConfigError):
        apply_channel_config(store, config, secret=SECRET, apply=True)
    assert _count(store, "channel_routes") == 0


def test_one_active_private_route_per_thread(store: GatewayStore) -> None:
    _seed_verified(store)

    # Two conversations in one import claiming the same thread.
    data = copy.deepcopy(PLAN_EXAMPLE)
    data["routes"][1]["profile"] = "home"
    data["routes"][1]["thread"] = "th1"
    config = ChannelConfigSpec.model_validate_json(json.dumps(data))
    assert validate_channel_config(store, config, secret=SECRET) == [
        "thread th1 would have two active routes"
    ]
    with pytest.raises(ChannelConfigError):
        apply_channel_config(store, config, secret=SECRET, apply=True)
    assert _count(store, "channel_routes") == 0

    # An already active route also blocks a different conversation on its thread.
    single = copy.deepcopy(PLAN_EXAMPLE)
    single["profiles"] = single["profiles"][:1]
    single["routes"] = single["routes"][:1]
    apply_channel_config(
        store, ChannelConfigSpec.model_validate_json(json.dumps(single)), secret=SECRET, apply=True
    )
    second = copy.deepcopy(single)
    second["routes"][0]["installation"] = "botB"
    errors = validate_channel_config(
        store, ChannelConfigSpec.model_validate_json(json.dumps(second)), secret=SECRET
    )
    assert errors == ["thread th1 already has an active route"]


def test_list_redacted_hides_delivery_coordinates(store: GatewayStore) -> None:
    _seed_verified(store)
    config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
    apply_channel_config(store, config, secret=SECRET, apply=True)

    listing = list_redacted(store, org="o1")
    assert [profile["id"] for profile in listing["profiles"]] == ["home", "office"]
    assert [route["profile_id"] for route in listing["routes"]] == ["home", "office"]
    assert all(route["active"] is True for route in listing["routes"])
    assert all(
        set(route)
        == {"route_key", "profile_id", "version", "owner", "thread", "active", "generation"}
        for route in listing["routes"]
    )

    # Neither raw provider identifiers nor opaque routing keys leak into the list.
    protected = {"botA", "botB"}
    for table, column in (
        ("gateway_bindings", "account_id"),
        ("channel_destination_coordinates", "destination"),
    ):
        protected |= {row[0] for row in store.connection.execute(f"SELECT {column} FROM {table}")}
    text = json.dumps(listing)
    for value in protected:
        assert value not in text

    # Redaction is a view: the protected lookup still holds the coordinates.
    coordinates = store.connection.execute(
        "SELECT account, chat, topic FROM channel_destination_coordinates"
    ).fetchall()
    assert {tuple(row) for row in coordinates} == {("42", "42", "root")}


def test_legacy_records_are_preserved(tmp_path: Path) -> None:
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
        _seed_verified(store)
        config = ChannelConfigSpec.model_validate_json(json.dumps(PLAN_EXAMPLE))
        apply_channel_config(store, config, secret=SECRET, apply=True)

        legacy = store.get_request("legacy-req")
        assert legacy is not None
        assert legacy.installation_id == ""  # old records stay preserved unchanged
        assert _count(store, "channel_routes") == 2  # new tables coexist with the old
    finally:
        store.close()


def test_operator_script_validates_and_dry_runs(
    store: GatewayStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_verified(store)
    config_path = tmp_path / "channels.json"
    config_path.write_text(json.dumps(PLAN_EXAMPLE), encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from configure_channel_profiles import main

    common = ["--config", str(config_path), "--db", store.db_path, "--secret", SECRET.decode()]
    assert main(["validate", *common]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True

    assert main(["apply", *common]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert _count(store, "channel_routes") == 0  # dry run by default

    assert main(["apply", *common, "--apply"]) == 0
    assert _count(store, "channel_routes") == 2


def test_one_import_targets_one_organization(store: GatewayStore) -> None:
    _seed_verified(store)
    data = copy.deepcopy(PLAN_EXAMPLE)
    data["routes"][1]["org"] = "o2"
    config = ChannelConfigSpec.model_validate_json(json.dumps(data))
    assert validate_channel_config(store, config, secret=SECRET) == [
        "one import must target a single organization"
    ]
    with pytest.raises(ChannelConfigError):
        apply_channel_config(store, config, secret=SECRET, apply=True)
