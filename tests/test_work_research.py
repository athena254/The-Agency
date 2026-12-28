import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from agency.tools.builtin.web import WebFetchTool, WebSearchTool
from agency.tools.external import FeloSearchTool
from agency.tools.registry import ToolRegistry
from agency.work_dispatch import Executor, WorkspaceDispatcher
from agency.work_research import ResearchPlan
from tests.test_board_scope import COOKIE_NAME, _make_app, _setup_store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "valid",
        "fallback",
        "empty",
        "passage",
        "bad_passage",
        "wrong_answer",
        "late_hit",
        "retry",
        "timeout",
        "invented",
        "snippet",
        "wrong_id",
        "extra_url",
        "fetch_failed",
        "revoked",
        "private",
        "no_grant",
        "no_plan",
    ],
)
async def test_cited_workspace_answer(tmp_path, mode, monkeypatch):
    store = _setup_store(tmp_path / "research.db")
    session = store.open_session("alice")
    calls = []
    quote = "The museum opened in 1987."

    def respond(request):
        calls.append(request.url.path)
        if "duckduckgo" in request.url.host:
            if mode in ("fallback", "empty"):
                return httpx.Response(200, text="<html></html>")
            assert request.url.params["q"] == "museum history"
            if mode == "revoked":
                store.revoke_session(session.token)
            url = (
                "https://127.0.0.1/private"
                if mode == "private"
                else "https://museum.example/history"
            )
            if mode == "late_hit":
                return httpx.Response(
                    200,
                    text="".join(
                        f'<a class="result__a" href="https://museum.example/{path}">History</a>'
                        for path in ("missing1", "missing2", "missing3", "history")
                    ),
                )
            return httpx.Response(
                200,
                text=f'<a class="result__a" href="{url}">History</a><a class="result__snippet">The museum opened in 2010.</a>',
            )
        if request.url.host == "openapi.felo.ai":
            assert mode == "fallback"
            assert json.loads(request.content)["query"] == "museum history"
            return httpx.Response(
                200,
                json={
                    "resources": [
                        {
                            "link": "https://museum.example/history",
                            "snippet": "The museum opened in 2010.",
                        }
                    ]
                },
            )
        if request.url.path.startswith("/missing"):
            return httpx.Response(403)
        if request.url.path == "/history":
            return httpx.Response(302, headers={"Location": "https://museum.example/archive"})
        assert request.url.path == "/archive"
        return httpx.Response(503 if mode == "fetch_failed" else 200, text=f"<p>{quote}</p>")

    transport = httpx.MockTransport(respond)
    registry = ToolRegistry()
    registry.register(WebSearchTool(transport=transport))
    registry.register(
        WebFetchTool(transport=transport, dns_resolver=lambda host: ["93.184.216.34"])
    )
    monkeypatch.setenv("FELO_API_KEY", "fixture")
    registry.register(FeloSearchTool(transport=transport))
    plan = ResearchPlan(registry, query="museum history", felo_fallback=mode == "fallback")

    async def model(prompt, evidence):
        calls.append("model")
        assert quote in evidence and "2010" not in evidence
        if mode in ("retry", "timeout") and calls.count("model") == 1:
            from agency.work_dispatch import Throttled

            raise Throttled() if mode == "retry" else httpx.ReadTimeout("provider stalled")
        if mode == "wrong_answer":
            return '{"passage":1,"answer":"1999"}'
        if mode == "bad_passage":
            return '{"passage":0,"answer":"1987"}'
        if mode in ("passage", "retry", "timeout", "late_hit"):
            return '{"passage":1,"answer":"1987"}'
        choice = {"source": 1, "quote": quote}
        if mode == "invented":
            choice["quote"] = "The museum opened in 1999."
        if mode == "snippet":
            choice["quote"] = "The museum opened in 2010."
        if mode == "wrong_id":
            choice["source"] = 2
        if mode == "extra_url":
            choice["url"] = "https://forged.example/"
        return json.dumps(choice)

    def resolve(binding):
        return Executor(
            "researcher", model, "free", 0, research=None if mode == "no_plan" else plan
        )

    pool = WorkspaceDispatcher(
        store, resolve, authorize=None if mode == "no_grant" else lambda ex: None
    )
    app = _make_app(store, work_queue=pool)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers={"Cookie": f"{COOKIE_NAME}={session.token}"},
        ) as c:
            payload = {
                "request_id": "museum",
                "message": "When did the museum open? Cite a source.",
            }
            assert (await c.post("work", json=payload)).status_code == 202
            await pool.drain()
            if mode in ("retry", "timeout"):
                import sqlite3

                with sqlite3.connect(store.db_path) as db:
                    db.execute(
                        "UPDATE wq_assignments SET backoff_until=NULL WHERE status='pending'"
                    )
                restarted = WorkspaceDispatcher(store, resolve, authorize=lambda ex: None)
                await restarted.drain()
                assert calls.count("model") == 2
                assert calls.count("/archive") == 1
            result = await c.get("work/museum")
            if mode == "revoked":
                assert result.status_code in (401, 403)
                assert len(calls) == 1
                return
            status = result.json()
            if mode in ("valid", "late_hit", "passage", "retry", "timeout", "fallback"):
                assert status["state"] == "completed", status
                citation = status["citations"][0]
                assert citation["url"] == "https://museum.example/archive"
                assert citation["quote"] == quote and len(citation["text_sha256"]) == 64
                assert quote in status["answer"] and citation["url"] in status["answer"]
                assert (await c.post("work", json=payload)).json()["replayed"]
                await pool.drain()
                assert len(calls) == (
                    7
                    if mode == "late_hit"
                    else 5
                    if mode in ("retry", "timeout", "fallback")
                    else 4
                )
            else:
                assert status["state"] in ("blocked", "failed")
                assert "https://" not in str(status)
                if mode in ("no_grant", "no_plan"):
                    assert not calls
                if mode in ("private", "fetch_failed", "empty"):
                    assert "model" not in calls and "/private" not in calls
                else:
                    if mode not in ("no_grant", "no_plan"):
                        assert "model" in calls
    finally:
        store.close()
        registry.close()


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("When did Mount Saint Helens erupt?", "Mount_Saint_Helens"),
        ("What is the boiling point of ethanol?", "Ethanol"),
        ("Where was the 1998 World Cup held?", "1998_World_Cup"),
        ("Who wrote Pride and Prejudice?", "Pride_and_Prejudice"),
    ],
)
def test_topic_from_public_question(query, topic):
    from agency.work_research import _reference_urls

    urls = _reference_urls(query)
    assert "https://en.wikipedia.org/wiki/" + topic in urls
    assert len(urls) <= 3


def test_reference_lookup_respects_query_restrictions():
    from agency.work_research import _reference_urls

    assert not _reference_urls("site:example.org What is Lake Superior?")
    assert not _reference_urls("https://private.example/a")


def test_long_sentence_passages_stay_verbatim():
    from agency.work_research import _passages

    body = "menu " * 42 + "The lighthouse was built in 1884 in heavy seas " + "waves " * 50
    choices = _passages(body, "When was the lighthouse built?")
    assert any("lighthouse was built in 1884" in x for x in choices)
    assert all(x in body and len(x.split()) <= 25 for x in choices)


def test_table_boundaries_and_focused_passages():
    from agency.tools.builtin.web import extract_text
    from agency.work_research import _passages

    body = extract_text(
        "<nav>Skip Home Menu</nav><table><tr><th>Artist</th><td>Alex</td></tr><tr><th>Year</th><td>1956</td></tr></table>"
    )
    assert body == "Artist Alex Year 1956"
    passages = _passages(
        "Example Island has a flag. Its capital city is Sampleton.",
        "What is the capital city of Example Island",
    )
    assert passages[0] == "Its capital city is Sampleton."


def test_passage_does_not_run_into_next_sentence():
    from agency.work_research import _passages

    assert _passages("Mount Kent is tall.[2] Its slopes are steep.", "Mount Kent") == [
        "Mount Kent is tall.[2]"
    ]


async def test_wiki_search_requires_fetched_evidence():
    from agency.tools.builtin.web import WikiSearchTool
    from agency.work_research import _retrieve

    paths = []

    def respond(request):
        paths.append(request.url.path)
        if "duckduckgo" in request.url.host:
            return httpx.Response(503)
        if request.url.path == "/w/api.php":
            return httpx.Response(
                200, json={"query": {"search": [{"title": "Museum history", "snippet": "Wrong"}]}}
            )
        assert request.url.path == "/wiki/Museum_history"
        return httpx.Response(200, text="<p>The museum opened in 1987.</p>")

    transport = httpx.MockTransport(respond)
    registry = ToolRegistry()
    registry.register(WebSearchTool(transport))
    registry.register(WikiSearchTool(transport))
    registry.register(
        WebFetchTool(transport=transport, dns_resolver=lambda host: ["93.184.216.34"])
    )
    plan = ResearchPlan(registry, query="museum history", wiki_search=True)
    results = await _retrieve(plan, "solo", "task", "museum history", lambda: None)
    assert "1987" in results[0]["quote"] and len(paths) == 3
