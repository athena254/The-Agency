"""Tests for Telegram Markdown->HTML formatting, tag-aware splitting, and templates."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from agency.telegram.adapter import TelegramAdapter
from agency.telegram.config import TelegramConfig
from agency.telegram.formatting import (
    convert_tables_to_bullets,
    markdown_to_telegram_html,
    split_html_for_delivery,
)
from agency.telegram.gateway_client import ButlerGatewayClient
from agency.telegram.handler import TelegramHandler


def test_markdown_to_telegram_html_headings_emphasis_and_escaping() -> None:
    src = (
        "### Summary\n"
        "Use **bold**, *italic*, ~~old~~, and a < b & c > d.\n"
        "> Quoted line\n"
        "> Second line\n"
        "Check [docs](https://example.com/a?x=1&y=2) and [bad](javascript:alert(1))."
    )
    rendered = markdown_to_telegram_html(src)
    assert "<b>Summary</b>" in rendered
    assert "<b>bold</b>" in rendered
    assert "<i>italic</i>" in rendered
    assert "<s>old</s>" in rendered
    assert "a &lt; b &amp; c &gt; d" in rendered
    assert "<blockquote>Quoted line\nSecond line</blockquote>" in rendered
    assert '<a href="https://example.com/a?x=1&amp;y=2">docs</a>' in rendered
    assert "javascript:" not in rendered


def test_markdown_to_telegram_html_preserves_code_and_escapes_inner_html() -> None:
    src = (
        "Inline `<script>alert(1)</script>` and **outside**.\n\n"
        "```python\n"
        "if x < 10 and y > 2:\n"
        "    print('**not bold**')\n"
        "```"
    )
    rendered = markdown_to_telegram_html(src)
    assert "<code>&lt;script&gt;alert(1)&lt;/script&gt;</code>" in rendered
    assert "<b>outside</b>" in rendered
    assert (
        "<pre><code class=\"language-python\">if x &lt; 10 and y &gt; 2:\n    print('**not bold**')</code></pre>"
        in rendered
    )


def test_convert_tables_to_bullets() -> None:
    src = (
        "| Service | Port | Status |\n"
        "| --- | --- | --- |\n"
        "| Pilot | 47110 | ok |\n"
        "| Butler | 8001 | ok |"
    )
    out = convert_tables_to_bullets(src)
    assert "• **Pilot** — Port: 47110, Status: ok" in out
    assert "• **Butler** — Port: 8001, Status: ok" in out


def test_split_html_for_delivery_balances_tags_across_chunks() -> None:
    html_text = "<pre>" + ("line of code\n" * 20) + "</pre>"
    chunks = split_html_for_delivery(html_text, 120)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 120
        assert chunk.startswith("<pre>")
        assert chunk.endswith("</pre>")


@pytest.mark.asyncio
async def test_adapter_send_message_html_mode_and_fallback() -> None:
    payloads: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payloads.append(body)
        if len(payloads) == 1:
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        if len(payloads) == 2:
            return httpx.Response(
                400,
                json={"ok": False, "description": "Bad Request: can't parse entities"},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2}})

    adapter = TelegramAdapter(TelegramConfig(bot_token="FAKE_TOKEN", parse_mode="HTML"))
    adapter._client = httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        base_url="https://api.telegram.org/botFAKE_TOKEN",
    )
    try:
        await adapter.send_message(123, "**Hello** <world>")
        await adapter.send_message(123, "Fallback *test*")
    finally:
        await adapter.close()

    assert payloads[0]["parse_mode"] == "HTML"
    assert payloads[0]["text"] == "<b>Hello</b> &lt;world&gt;"
    assert payloads[1]["parse_mode"] == "HTML"
    assert "parse_mode" not in payloads[2]
    assert payloads[2]["text"] == "Fallback *test*"


@pytest.mark.asyncio
async def test_agents_grouped_by_domain_and_task_formatted() -> None:
    gateway = AsyncMock()
    gateway.list_agents.return_value = [
        {"name": "Coder", "domain": "coding"},
        SimpleNamespace(name="Reviewer", domain="coding"),
        {"name": "Researcher", "domain": "research"},
    ]
    gateway.task_status.return_value = {
        "request_id": "req-123",
        "state": "running",
        "task_id": "task-456",
        "failures": ["step 1 failed"],
    }
    cfg = TelegramConfig(bot_token="FAKE_TOKEN", allowed_user_ids=[101])
    handler = TelegramHandler(cfg, butler=gateway)
    handler._adapter.send_message = AsyncMock()  # type: ignore[method-assign]

    agents_reply = await handler._system_answer("/agents", sender="telegram:101")
    assert "**coding** (2): Coder, Reviewer" in agents_reply
    assert "**research** (1): Researcher" in agents_reply

    task_reply = await handler._task_command("/status", "req-123", sender="telegram:101")
    assert "📋 **Task** `req-123`" in task_reply
    assert "• **State:** running" in task_reply
    assert "• **Worker task:** `task-456`" in task_reply
    assert "  - step 1 failed" in task_reply
    await handler.close()


@pytest.mark.asyncio
async def test_butler_gateway_client_appends_agent_attribution_footer() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response": "Here is the analysis.",
                "agent_name": "Research Advisor",
                "agent_id": "research-advisor",
                "domain": "research",
                "request_id": "req-99",
            },
        )

    client = ButlerGatewayClient("http://127.0.0.1:8001", token="tok")
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        base_url="http://127.0.0.1:8001",
    )
    try:
        reply = await client.handle_message("hi", "telegram:101", {})
    finally:
        await client.close()

    assert "Here is the analysis." in reply
    assert "🤖 **Agent:** Research Advisor (research)" in reply
    assert "Ref: req-99" in reply


@pytest.mark.parametrize(
    "state, label",
    [
        ("queued", "Queued for"),
        ("completed", "Result from"),
        ("failed", "Task failed for"),
        ("uncertain", "Outcome unconfirmed for"),
    ],
)
async def test_butler_reports_receipt_state(state, label, monkeypatch):
    client = ButlerGatewayClient("http://127.0.0.1:8001", token="tok")
    receipt = {
        "response": "Worker text",
        "state": state,
        "agent_name": "Ada",
        "task_id": "task-1",
        "request_id": "ref-1",
    }
    monkeypatch.setattr(client, "_request_json", AsyncMock(return_value=receipt))
    try:
        text, pending = await client.submit_message("research solar", "telegram:101", {})
    finally:
        await client.close()
    assert text == f"Butler · {label} Ada\n\nWorker text\n\nRef: ref-1"
    assert pending == ("ref-1" if state in {"queued", "uncertain"} else None)


def test_delayed_report_uses_private_worker_record():
    result = {
        "state": "completed",
        "private_result": {"kind": "result", "text": "Answer", "agent_name": "Ada"},
    }
    text = TelegramHandler._render_task("/status", "ref-1", result)
    assert text.startswith("Butler · Result from Ada · ref-1")
    assert text.endswith("Answer")
