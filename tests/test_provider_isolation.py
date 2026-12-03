"""Provider isolation: NVIDIA for the task LLM, Forge keeps its own models."""

from __future__ import annotations

import pytest


def test_load_config_uses_nvidia_key_for_openai() -> None:
    from agency.llm.config import ProviderKind, load_config

    config = load_config(
        load_dotenv=False,
        env={
            "LLM_PROVIDER": "openai",
            "LLM_BASE_URL": "https://integrate.api.nvidia.com/v1",
            "LLM_MODEL": "moonshotai/kimi-k3.1-pro",
            "NVIDIA_API_KEY": "test-nvidia-key",
        },
    )
    assert config.provider is ProviderKind.OPENAI
    assert config.api_key is not None
    assert config.api_key.get_secret_value() == "test-nvidia-key"
    assert str(config.base_url) == "https://integrate.api.nvidia.com/v1"
    assert config.model == "moonshotai/kimi-k3.1-pro"


def test_legacy_adapter_uses_nvidia_key_when_no_generic_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agency.llm.adapter import LLMAdapter

    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AGENCY_LLM_MODEL", "moonshotai/kimi-k3.1-pro")
    monkeypatch.setenv("AGENCY_LLM_BASE_URL", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setenv("AGENCY_LLM_API_KEY", "")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-nvidia-key")

    adapter = LLMAdapter()
    assert adapter._api_key == "test-nvidia-key"


def test_forge_config_ignores_agency_task_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    from agency.forge.model_config import load_forge_config

    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AGENCY_LLM_API_KEY", "task-llm-key")
    monkeypatch.setenv("AGENCY_LLM_BASE_URL", "https://task.example/v1")
    monkeypatch.setenv("AGENCY_LLM_MODEL", "task-model")
    monkeypatch.setenv("AGENCY_FORGE_LLM_PROVIDER", "openai")
    monkeypatch.setenv("AGENCY_FORGE_LLM_API_KEY", "forge-key")
    monkeypatch.setenv("AGENCY_FORGE_LLM_BASE_URL", "https://forge.example/v1")
    monkeypatch.setenv("AGENCY_FORGE_LLM_MODEL", "forge-model")

    config = load_forge_config()
    assert config.api_key is not None
    assert config.api_key.get_secret_value() == "forge-key"
    assert str(config.base_url) == "https://forge.example/v1"
    assert config.model == "forge-model"


def test_google_review_mode_fails_closed_without_google_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agency.llm.config as llm_config
    from agency.forge.reviewer import build_review_llm

    monkeypatch.setenv("AGENCY_FORGE_REVIEW_PROVIDER", "google")
    monkeypatch.setattr(llm_config, "load_named_provider", lambda *args, **kwargs: None)
    assert build_review_llm() is None
