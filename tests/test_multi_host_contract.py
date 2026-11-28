"""Portable multi-host contract: validation, plan-only launch, honest caveats."""

from __future__ import annotations

import pytest

from agency.consensus import multi_host_contract as contract
from agency.consensus.multi_host_contract import (
    EXECUTION_REFUSED,
    NOT_PROVED,
    SCHEMA,
    AdvertisedAddress,
    ExecutionRefused,
    MultiHostContractError,
    PeerInput,
    build_config,
    execute_launch,
    plan_launch,
)

DIGEST = "b" * 64


def pid(letter: str) -> str:
    return "peer_" + letter * 32


def peer_input(
    letter: str, address: str, *, key: str | None = None, store: str | None = None
) -> PeerInput:
    return PeerInput(
        peer_id=pid(letter),
        address=address,
        key_path=key or f"/opt/agency/hosts/{letter}/validator.key",
        store_path=store or f"/opt/agency/hosts/{letter}/store",
    )


def make_config(peers=None, **overrides):
    values = {
        "label": "multi-host-contract-plan",
        "chain_id": "agency-beta",
        "genesis_digest": DIGEST,
        "transport_auth_required": True,
        "max_clock_skew_seconds": 30,
        "peers": peers
        if peers is not None
        else (peer_input("a", "127.0.0.1:26656"), peer_input("b", "192.168.100.37:26656")),
    }
    values.update(overrides)
    return build_config(**values)


def test_valid_config_builds_with_honest_plan_only_caveats() -> None:
    config = make_config()

    assert len(config.peers) == 2
    assert config.peers[0].address.loopback is True
    assert config.peers[1].address.loopback is False
    assert config.transport_auth_required is True
    assert config.max_clock_skew_seconds == 30
    assert config.plan_only is True
    assert "independent-host-resilience" in config.not_proved
    assert "byzantine-fault-tolerance" in config.not_proved
    assert "finality-proof" in config.not_proved
    assert set(config.not_proved) == set(NOT_PROVED)
    report = config.to_report()
    assert report["schema"] == SCHEMA
    assert report["plan_only"] is True
    assert "independent-host-resilience" in report["not_proved"]
    assert "resilience_proven" not in report


@pytest.mark.parametrize(
    ("value", "loopback"),
    [
        ("127.0.0.1:26656", True),
        ("tcp://127.0.0.1:26656", True),
        ("[::1]:26656", True),
        ("192.168.100.37:26656", False),
        ("10.0.0.9:26656", False),
    ],
)
def test_address_parses_and_classifies_loopback(value: str, loopback: bool) -> None:
    address = AdvertisedAddress.parse(value)

    assert address.loopback is loopback
    assert address.as_laddr().startswith("tcp://")
    assert address.as_laddr().endswith(f":{address.port}")


def test_ipv6_address_keeps_bracketed_laddr() -> None:
    assert AdvertisedAddress.parse("[::1]:26656").as_laddr() == "tcp://[::1]:26656"


@pytest.mark.parametrize(
    "value",
    [
        "0.0.0.0:26656",
        "224.0.0.1:26656",
        "256.1.1.1:26656",
        "localhost:26656",
        "not-an-address",
        "127.0.0.1:0",
        "127.0.0.1:70000",
        "tcp://",
        "",
    ],
)
def test_ambiguous_or_malformed_address_rejected(value: str) -> None:
    with pytest.raises(MultiHostContractError):
        AdvertisedAddress.parse(value)


def test_duplicate_peer_ids_rejected() -> None:
    with pytest.raises(MultiHostContractError, match="duplicate peer id"):
        make_config(
            peers=(
                peer_input("a", "127.0.0.1:26656"),
                peer_input("a", "192.168.100.37:26656", store="/opt/agency/hosts/other/store"),
            )
        )


def test_duplicate_advertised_addresses_rejected() -> None:
    with pytest.raises(MultiHostContractError, match="duplicate advertised address"):
        make_config(
            peers=(
                peer_input("a", "127.0.0.1:26656"),
                peer_input("b", "tcp://127.0.0.1:26656"),
            )
        )


@pytest.mark.parametrize(
    "peers",
    [
        (
            peer_input("a", "127.0.0.1:26656"),
            peer_input("b", "192.168.100.37:26656", key="/opt/agency/hosts/a/validator.key"),
        ),
        (
            peer_input("a", "127.0.0.1:26656"),
            peer_input("b", "192.168.100.37:26656", store="/opt/agency/hosts/a/store"),
        ),
        (
            peer_input("a", "127.0.0.1:26656", key="/opt/agency/hosts/a/store"),
            peer_input("b", "192.168.100.37:26656"),
        ),
        (
            peer_input("a", "127.0.0.1:26656", key="/opt/agency/hosts/a/../b/validator.key"),
            peer_input("b", "192.168.100.37:26656"),
        ),
    ],
)
def test_shared_or_aliased_key_store_paths_rejected(peers) -> None:
    with pytest.raises(MultiHostContractError, match="key|store"):
        make_config(peers=peers)


def test_relative_paths_rejected() -> None:
    with pytest.raises(MultiHostContractError, match="absolute"):
        make_config(
            peers=(
                peer_input("a", "127.0.0.1:26656", key="relative.key"),
                peer_input("b", "192.168.100.37:26656"),
            )
        )


def test_transport_authentication_is_required() -> None:
    with pytest.raises(MultiHostContractError, match="transport authentication"):
        make_config(transport_auth_required=False)


@pytest.mark.parametrize("digest", ["abc", "C" * 64, "z" * 64])
def test_bad_genesis_digest_rejected(digest: str) -> None:
    with pytest.raises(MultiHostContractError, match="genesis digest"):
        make_config(genesis_digest=digest)


@pytest.mark.parametrize("skew", [0, -1, 301, 10_000])
def test_clock_skew_out_of_bounds_rejected(skew: int) -> None:
    with pytest.raises(MultiHostContractError, match="clock skew"):
        make_config(max_clock_skew_seconds=skew)


def test_clock_skew_bounds_are_inclusive() -> None:
    assert make_config(max_clock_skew_seconds=1).max_clock_skew_seconds == 1
    assert make_config(max_clock_skew_seconds=300).max_clock_skew_seconds == 300


def test_planner_is_deterministic_and_scoped_to_target_host() -> None:
    config = make_config()

    plan = plan_launch(config, pid("a"))

    assert plan == plan_launch(config, pid("a"))
    assert plan.peer_id == pid("a")
    assert "/opt/agency/hosts/a/validator.key" in plan.argv
    assert "/opt/agency/hosts/a/store" in plan.argv
    assert "/opt/agency/hosts/b/validator.key" not in plan.argv
    assert " ".join(plan.argv).count(pid("a")) == 1
    persistent = plan.argv[plan.argv.index("--persistent-peers") + 1]
    assert pid("b") in persistent
    assert pid("a") not in persistent
    assert plan.command() == plan_launch(config, pid("a")).command()
    assert plan.plan_only is True
    assert "independent-host-resilience" in plan.not_proved


def test_planner_rejects_unknown_target() -> None:
    with pytest.raises(MultiHostContractError, match="unknown target peer"):
        plan_launch(make_config(), pid("z"))


def test_execution_is_refused_and_no_process_module_is_imported() -> None:
    with pytest.raises(ExecutionRefused) as excinfo:
        execute_launch(make_config(), pid("a"))

    assert str(excinfo.value) == EXECUTION_REFUSED
    assert "plan" in EXECUTION_REFUSED.lower()
    assert not hasattr(contract, "subprocess")
    assert not hasattr(contract, "socket")
    assert not hasattr(contract, "httpx")
