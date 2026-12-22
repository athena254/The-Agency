"""Exercise shared workers through authenticated HTTP with a deterministic model."""

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.orchestrator import AgencyOrchestrator
from agency.tools.builtin.memory import MemoryQueryTool, MemoryWriteTool


def test_private_worker_memory_survives_restart(tmp_path, monkeypatch):
    tokens = tmp_path / "tokens.json"
    users = ["shop0", "shop1"]
    keys = {user: "synthetic-bearer-token-for-tests-" + user for user in users}
    tokens.write_text(
        json.dumps([{"token": keys[user], "caller_id": user, "role": "owner"} for user in users])
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens))
    monkeypatch.setenv("BUTLER_LLM_STARTUP_CHECK", "off")
    seen = []

    async def model(*, task, ctx, **kwargs):
        seen.append(ctx.agent_id)
        if "save marker" in task:
            saved = await MemoryWriteTool().run({"content": "PineappleMarker"}, ctx)
            assert saved.ok
            answer = "PineappleMarker"
        else:
            result = await MemoryQueryTool().run({"query": "PineappleMarker"}, ctx)
            assert result.ok
            answer = "PineappleMarker" if result.output else "unknown"
        return SimpleNamespace(status="completed", final_answer=answer, steps=[], llm_calls=1)

    monkeypatch.setattr("agency.orchestrator._run_tool_loop_with_retry", model)
    for attempt in range(2):
        orch = AgencyOrchestrator(memory_db_path=str(tmp_path / "memory.db"))
        threads = ThreadStore(str(tmp_path / "threads.db"))
        if attempt == 0:
            thread_ids = {}
            for user, space in [("shop0", "one"), ("shop1", "one"), ("shop0", "two")]:
                workspace = threads.create_workspace(user, space)
                thread_ids[user, space] = threads.create_thread(user, workspace.id, space).id
        cfg = ButlerConfig(
            llm_provider="echo",
            persona_enabled=False,
            gateway_db=str(tmp_path / "gateway.db"),
            forge_db=str(tmp_path / "forge.db"),
            forge_repo=str(tmp_path),
        )
        service = ButlerService(config=cfg, orchestrator=orch, thread_store=threads)
        app = create_app(cfg)
        app.state.butler = service
        app.state.orchestrator = orch
        with TestClient(app) as client:
            client.portal.call(orch.start_dispatcher)
            orch._tool_driver = object()

            def ask(user, action, workspace="one", *, attempt=attempt, thread_ids=thread_ids):
                res = client.post(
                    "/v1/message",
                    json={
                        "message": "Research the following customer order and " + action,
                        "context": {
                            "thread_id": thread_ids[user, workspace],
                            "sender": "shop0",
                            "memory_scope": "shop0",
                            "request_id": f"q-{attempt}-{len(seen)}",
                        },
                    },
                    headers={"Authorization": "Bearer " + keys[user]},
                )
                assert res.status_code == 200, res.text
                return res.json()["response"]

            if attempt == 0:
                assert "PineappleMarker" in ask("shop0", "save marker")
            assert "unknown" in ask("shop1", "recall marker")
            assert "unknown" in ask("shop0", "recall marker", "two")
            assert "PineappleMarker" in ask("shop0", "recall marker")
        threads.close()
    assert len(seen) == 7 and len(set(seen)) == 1
