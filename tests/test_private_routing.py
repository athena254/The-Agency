"""Private owner routing, failover and rolling quota policy."""

import json

import httpx
import pytest
from pydantic import SecretStr

from agency.admission.models import OwnerTaskRequest
from agency.admission.service import OwnerPilotService
from agency.butler.config import ButlerConfig, resolve_butler_llm_config
from agency.butler.workers import WorkerConfig, _transport_config
from agency.telegram.budget_store import BetaBudgetStore
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import terminal

concrete = concrete_fixture


async def test_owner_windows_do_not_change_telegram_or_turn_caps(tmp_path):
    store = BetaBudgetStore(str(tmp_path / "quota.db"), unlimited_owner_windows=True)
    await store.initialize()
    try:
        for i in range(1, 23):
            row = await store.reserve_request("owner-pilot:v1", i, 1)
            assert row.allowed
            await store.mark_running("owner-pilot:v1", i, 1, capability=row.capability)
            for _ in range(8):
                assert await store.reserve_model_call(
                    "owner-pilot:v1", i, 1, capability=row.capability
                )
            assert not await store.reserve_model_call(
                "owner-pilot:v1", i, 1, capability=row.capability
            )
        for i in range(1, 7):
            assert (await store.reserve_request("bot", i, 1)).allowed == (i <= 5)
    finally:
        await store.close()


@pytest.mark.parametrize(
    "butler,status", [(True, 200), (False, 200), (False, 429), (True, 429), (False, 500)]
)
async def test_private_turn_routes(concrete, monkeypatch, butler, status):
    c = concrete
    seen = []

    async def reply(request):
        seen.append(
            (
                request.url.host,
                request.headers["Authorization"],
                json.loads(request.content)["model"],
            )
        )
        if len(seen) == 1 and status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"final":"ok"}'}}]})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: c["client"](transport=httpx.MockTransport(reply), **kw)
    )

    def route(name):
        return c["config"].model_copy(
            update={
                "base_url": f"https://{name}.invalid/v1",
                "model": name,
                "api_key": SecretStr(name),
            }
        )

    c["backend"].unlimited_owner_windows = True
    service = OwnerPilotService(
        butler=c["butler"],
        store=c["store"],
        budget=c["budget"],
        audit=c["audit"],
        provider_config=route("agent"),
        butler_config=route("butler"),
        agent_fallback=route("backup"),
        owner_id="owner",
    )
    try:
        await service.start()
        owner = c["owner"]
        assert (await service.capabilities(owner)).limits.requests_per_hour == 0
        _, thread = await service.create_thread(owner, "thread", "Test")
        view = await service.submit(
            owner,
            OwnerTaskRequest(request_id="first", thread_id=thread.id, message="Say ok"),
            butler_turn=butler,
        )
        result = await terminal(service, owner, view.task_id)
        routes = ["butler" if butler else "agent"]
        if status == 429 and not butler:
            routes.append("backup")
        assert seen == [(name + ".invalid", "Bearer " + name, name) for name in routes]
        assert result.usage.model_attempts == len(routes)
        assert (await service.capabilities(owner)).uncertainty_blocked == (status == 500)
        if status == 200 or len(routes) == 2:
            assert result.state == "COMPLETED"
        elif status == 429:
            assert result.state == "FAILED"
    finally:
        await service.stop()


def test_separate_worker_and_butler_keys(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("GOOGLE_API_KEY=worker-key\nNARA_API_KEY=butler-key\n")
    monkeypatch.setenv("AGENCY_ENV_FILE", str(env))
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("NARA_API_KEY", raising=False)
    cfg = ButlerConfig(
        llm_provider="openai", llm_base_url="https://router.bynara.id/v1", _env_file=None
    )
    assert resolve_butler_llm_config(cfg, {"AGENCY_LLM_API_KEY": "agent"}).api_key is None
    worker = WorkerConfig(
        database=env, workspace="private", provider="google-flash", models=["gemini-3.5-flash-lite"]
    )
    assert _transport_config(worker)[1]["Authorization"] == "Bearer worker-key"
    monkeypatch.setenv("GOOGLE_API_KEY", "butler-key")
    with pytest.raises(ValueError):
        _transport_config(worker)
