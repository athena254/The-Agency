"""Installation namespaces: two bots never share a channel key."""

from __future__ import annotations

import pytest

from agency.gateway.channel_keys import channel_key

SECRET = b"fixture-secret"


def test_installations_do_not_collide() -> None:
    def key(bot: str) -> str:
        return channel_key(b"fixture", "request", "o1", "telegram", bot, "42", "42", "root", "7")

    assert key("A") == key("A")
    assert key("A") != key("B")
    assert len(key("A")) <= 128


def test_key_changes_with_organization_topic_account_and_kind() -> None:
    base = ("o1", "telegram", "botA", "42", "42", "root", "7")
    reference = channel_key(SECRET, "request", *base)
    assert channel_key(SECRET, "event", *base) != reference
    for index, replacement in ((0, "o2"), (3, "43"), (4, "43"), (5, "topic-9"), (6, "8")):
        changed = list(base)
        changed[index] = replacement
        assert channel_key(SECRET, "request", *changed) != reference


def test_ambiguous_separators_do_not_collide() -> None:
    assert channel_key(SECRET, "request", "a", "b:c") != channel_key(SECRET, "request", "a:b", "c")
    assert channel_key(SECRET, "request", "a", "b") != channel_key(SECRET, "request", "a:b")


def test_missing_identity_fails_closed() -> None:
    with pytest.raises(ValueError):
        channel_key(b"", "request", "o1")
    with pytest.raises(ValueError):
        channel_key(SECRET, "request")
    with pytest.raises(ValueError):
        channel_key(SECRET, "request", "o1", " ")
    with pytest.raises(ValueError):
        channel_key(SECRET, "", "o1")
