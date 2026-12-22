"""The free test launcher must keep each key paired with its own host."""

import os

import pytest

from agency.butler.config import ButlerConfig, resolve_butler_llm_config
from agency.forge.model_config import load_forge_config
from agency.llm.config import load_config
from scripts.free_models import MODELS, configure


@pytest.mark.parametrize("name", MODELS)
def test_free_model_resolution(monkeypatch, name):
    env = {
        "GOOGLE_API_KEY": "test-google",
        "NVIDIA_API_KEY": "test-nv",
        "LLM_API_KEY": "stale",
        "AGENCY_FORGE_REVIEW_API_KEYS": "stale",
    }
    configure(env, name, "lite", "super")
    for field, value in env.items():
        monkeypatch.setenv(field, value)
    route = resolve_butler_llm_config(ButlerConfig(_env_file=None))
    task = load_config(load_dotenv=False)
    forge = load_forge_config()
    host = "https://integrate.api.nvidia.com/v1"
    google = "https://generativelanguage.googleapis.com/v1beta/openai"
    source, model = MODELS[name]
    assert (route.model, route.api_key) == (model, "test-" + source)
    assert route.base_url == (host if source == "nv" else google)
    assert (task.model, task.base_url) == (MODELS["lite"][1], google)
    assert task.api_key.get_secret_value() == "test-google"
    assert (forge.model, forge.base_url) == (MODELS["super"][1], host)
    assert forge.api_key.get_secret_value() == "test-nv"
    assert os.environ["AGENCY_FORGE_REVIEW_API_KEYS"] == ""


def test_missing_provider_key_fails_before_changes():
    env = {"NVIDIA_API_KEY": "test-nv"}
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        configure(env, "nano", "lite", "super")
    assert env == {"NVIDIA_API_KEY": "test-nv"}
