"""Fail-closed two-family critic construction for risky Forge work."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from agency.forge.critic_providers import (
    CRITIC_FAMILIES_ENV,
    CriticUnavailableError,
    build_live_critics,
    configured_critic_families,
    resolve_critic_specs,
    verdict_from_text,
)
from agency.llm.config import LLMConfig, ProviderKind


def _config(provider: ProviderKind, model: str, *, key: bool = True) -> LLMConfig:
    return LLMConfig(
        provider=provider,
        model=model,
        api_key=SecretStr("sk-test-key") if key else None,
    )


def test_two_distinct_families_are_built_and_called() -> None:
    configs = {
        "a": _config(ProviderKind.ANTHROPIC, "model-a"),
        "b": _config(ProviderKind.OPENAI, "model-b"),
    }
    prompts: list[str] = []

    def generate(config: LLMConfig, prompt: str) -> str:
        prompts.append(config.model)
        return "APPROVE: tests passed"

    critics = build_live_critics(["a", "b"], loader=lambda name: configs[name], generate=generate)
    assert len(critics) == 2
    assert [c.model_family for c in critics] == ["anthropic:model-a", "openai:model-b"]
    assert critics[0].review("a diff") == "APPROVE"
    assert prompts == ["model-a"]


def test_one_family_fails_closed_with_named_reason() -> None:
    with pytest.raises(CriticUnavailableError) as exc:
        resolve_critic_specs(["a"], loader=lambda name: _config(ProviderKind.ANTHROPIC, "model-a"))
    assert exc.value.reason == "second_critic_unavailable"


def test_same_model_twice_is_not_two_families() -> None:
    with pytest.raises(CriticUnavailableError):
        resolve_critic_specs(
            ["a", "b"],
            loader=lambda name: _config(ProviderKind.ANTHROPIC, "shared-model"),
        )


def test_echo_and_keyless_remote_are_not_usable() -> None:
    configs = {
        "echo": _config(ProviderKind.ECHO, "echo"),
        "openai": _config(ProviderKind.OPENAI, "gpt", key=False),
        "local": _config(ProviderKind.OLLAMA, "qwen"),
        "google": _config(ProviderKind.GOOGLE, "gemini"),
    }
    specs = resolve_critic_specs(list(configs), loader=lambda name: configs[name])
    assert [spec.preset for spec in specs] == ["local", "google"]


def test_unknown_preset_fails_closed() -> None:
    def fail(name: str) -> LLMConfig:
        raise ValueError(f"Unknown preset {name}")

    with pytest.raises(CriticUnavailableError) as exc:
        resolve_critic_specs(["a", "b"], loader=fail)
    assert "cannot load" in exc.value.detail


def test_verdict_parsing_defaults_to_uncertain() -> None:
    assert verdict_from_text("REJECT: path traversal") == "REJECT"
    assert verdict_from_text("I think APPROVE") == "APPROVE"
    assert verdict_from_text("no clear verdict") == "UNCERTAIN"


def test_configured_families_are_read_without_logging(monkeypatch) -> None:
    monkeypatch.setenv(CRITIC_FAMILIES_ENV, " claude , gpt , ")
    assert configured_critic_families() == ("claude", "gpt")


# --------------------------------------------------------------------------- #
# X13: independent reviewers
# --------------------------------------------------------------------------- #
def test_critic_prompt_carries_spec_diff_and_test_evidence_sanitized() -> None:
    from agency.forge.critic_providers import MAX_PROMPT_CHARS, critic_prompt

    prompt = critic_prompt(
        "diff --git a/x.py" + chr(10) + "+token = 'sk-abcdefghijklmnop123456'",
        spec="REQ-01: the list sorts",
        test_evidence="pytest: 3 passed",
    )

    assert "REQ-01: the list sorts" in prompt
    assert "TEST EVIDENCE" in prompt and "pytest: 3 passed" in prompt
    assert "DIFF" in prompt
    assert "sk-abcdefghijklmnop123456" not in prompt  # redacted
    assert len(prompt) <= MAX_PROMPT_CHARS
    assert len(critic_prompt("d" * (MAX_PROMPT_CHARS * 2))) <= MAX_PROMPT_CHARS
