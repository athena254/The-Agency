import asyncio

import httpx
import pytest

from agency.llm.adapter import LLMAdapter
from agency.llm.zenllm import MODELS, free_rotation

BASE = "https://api.tokenrouter.com/v1"
MODEL = "deepseek/deepseek-v4.1-flash-1214-free"


def test_explicit_free_route_only(monkeypatch):
    monkeypatch.delenv("AGENCY_ZENLLM_FREE", raising=False)
    assert free_rotation("test", BASE, MODEL) is None
    monkeypatch.setenv("AGENCY_ZENLLM_FREE", "1")
    assert free_rotation("test", BASE, "paid") is None
    assert free_rotation("test", "http://localhost", MODEL) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, 429, 503, "empty", "timeout", "both", "invalid"])
async def test_free_models_switch_and_keep_provider_keys_separate(monkeypatch, failure):
    monkeypatch.setenv("AGENCY_ZENLLM_FREE", "1")
    monkeypatch.setenv("ZENLLM_API_KEY", "zen-fixture")
    monkeypatch.delenv("AGENCY_LLM_API_KEYS", raising=False)
    seen = []

    async def post(self, url, headers, json):
        model = json["model"]
        seen.append(model)
        req = httpx.Request("POST", url)
        if url.startswith(BASE):
            assert model == MODEL and headers["Authorization"] == "Bearer original"
        else:
            assert url == "https://api.zenllm.org/v1/chat/completions"
            assert headers["Authorization"] == "Bearer zen-fixture" and model in MODELS
            if failure == "both":
                return httpx.Response(429, request=req)
            if failure == "invalid":
                return httpx.Response(401, request=req)
            if len(seen) == 1 and failure:
                if failure == "timeout":
                    raise httpx.ReadTimeout("timeout")
                if failure == "empty":
                    return httpx.Response(200, json={"choices": []}, request=req)
                return httpx.Response(failure, request=req)
        await asyncio.sleep(0)
        return httpx.Response(200, json={"choices": [{"message": {"content": model}}]}, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    adapter = LLMAdapter(provider="openai", model=MODEL, api_key="original", base_url=BASE)
    if failure is None:
        results = await asyncio.gather(*(adapter.generate("hi") for _ in range(4)))
        assert results == list(MODELS) * 2
    elif failure in ("both", "invalid"):
        assert await adapter.generate("hi") == MODEL
        assert seen == ([MODELS[0], MODEL] if failure == "invalid" else [*MODELS, MODEL])
    else:
        assert await adapter.generate("hi") == MODELS[1]
        assert await adapter.generate("hi") == MODELS[1]
        assert seen == [*MODELS, MODELS[1]]
