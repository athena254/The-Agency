"""Checks for selecting Codex without using a live account."""

from unittest.mock import AsyncMock

import pytest

from agency.forge.routing import apply_route_model
from agency.llm import codex_cli
from agency.llm.adapter import LLMAdapter
from agency.llm.config import load_config
from agency.llm.router import LLMRouter


@pytest.mark.asyncio
async def test_codex_routes_through_chatgpt_login(monkeypatch, tmp_path):
    config = load_config(
        provider="codex",
        env={"OPENAI_API_KEY": "test-key"},
        load_dotenv=False,
    )
    assert config.api_key is None
    monkeypatch.setenv("CODEX_API_KEY", "test-key")
    monkeypatch.setattr(codex_cli.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(codex_cli.tempfile, "tempdir", str(tmp_path))
    process = AsyncMock()
    process.returncode = 0
    process.communicate.return_value = (b"hello", None)
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(codex_cli.asyncio, "create_subprocess_exec", spawn)

    assert await LLMRouter(LLMAdapter(config=config)).route("Hello") == "hello"
    assert spawn.call_args.args[-3:] == ("--model", "gpt-6-luna", "-")
    assert 'forced_login_method="chatgpt"' in spawn.call_args.args
    assert "CODEX_API_KEY" not in spawn.call_args.kwargs["env"]
    process.communicate.assert_awaited_once_with(b"Hello")


def test_forge_codex_worker_defaults_to_luna_and_preserves_an_explicit_model():
    assert apply_route_model(["codex", "exec"], "") == (
        ["codex", "exec", "--model", "gpt-6-luna"],
        "flag",
    )
    command = ["codex", "exec", "--model", "gpt-6.2-sol"]
    assert apply_route_model(command, "") == (command, "already-set")
