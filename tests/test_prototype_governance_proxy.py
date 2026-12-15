"""Narrow /v1 governance proxy on the prototype app.

Only three routes exist: GET proposals, GET proposal decision, POST ballot.
The pilot owner guard applies (a grant header alone never bypasses it),
Authorization + X-Agency-Grant forward verbatim to the loopback main API,
and a down upstream is an honest 503 — never fake data.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from httpx._client import AsyncClient as _RealAsyncClient

from tests.test_owner_pilot_api import api as api_fixture
from tests.test_owner_pilot_api import concrete  # noqa: F401 -- fixture dependency

api = api_fixture

GRANT = "test-grant-header-value"


def _install_stub(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """Route proxy upstream calls to a MockTransport handler.

    The pilot ``concrete`` fixture already patches ``httpx.AsyncClient``;
    this layer replaces it for the proxy client only (the proxy builds its
    client without a transport kwarg, so no duplicate-kwarg collision).
    """
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: _RealAsyncClient(transport=httpx.MockTransport(handler), **kw),
    )


def _plain_client(app: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1")


async def test_proposals_forwarded_with_headers(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _c, _app = api
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["authorization"] = request.headers.get("authorization")
        seen["grant"] = request.headers.get("x-agency-grant")
        return httpx.Response(200, json={"proposals": [{"proposal_id": "p1"}]})

    _install_stub(monkeypatch, handler)
    response = await client.get(
        "/v1/governance/proposals",
        headers={"X-Agency-Grant": GRANT},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"proposals": [{"proposal_id": "p1"}]}
    assert seen["method"] == "GET"
    assert seen["path"] == "/v1/governance/proposals"
    # The pilot owner bearer rides the fixture client's default Authorization.
    assert seen["authorization"] == "Bearer SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
    assert seen["grant"] == GRANT


async def test_decision_forwarded_verbatim_status(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _c, _app = api
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        return httpx.Response(207, json={"decision_id": "p9", "outcome": {"status": "open"}})

    _install_stub(monkeypatch, handler)
    response = await client.get("/v1/governance/proposals/p9/decision")
    assert response.status_code == 207, response.text
    assert response.json() == {"decision_id": "p9", "outcome": {"status": "open"}}
    assert seen["path"] == "/v1/governance/proposals/p9/decision"


async def test_ballot_post_forwarded_with_body(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _c, _app = api
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.content
        seen["grant"] = request.headers.get("x-agency-grant")
        return httpx.Response(200, json={"outcome": "passed", "quorum_met": True})

    _install_stub(monkeypatch, handler)
    payload = {"wire_hex": "abcd"}
    response = await client.post(
        "/v1/governance/ballot", json=payload, headers={"X-Agency-Grant": GRANT}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"outcome": "passed", "quorum_met": True}
    assert seen["method"] == "POST"
    assert seen["path"] == "/v1/governance/ballot"
    assert json.loads(seen["body"]) == payload
    assert seen["grant"] == GRANT


async def test_upstream_down_is_honest_503(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _c, _app = api

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    _install_stub(monkeypatch, handler)
    response = await client.get("/v1/governance/proposals")
    assert response.status_code == 503, response.text
    body = response.json()
    assert body["detail"]
    assert "proposals" not in body


async def test_no_token_gets_owner_401(api, monkeypatch: pytest.MonkeyPatch) -> None:
    _client, _c, app = api

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        return httpx.Response(200, json={"proposals": []})

    _install_stub(monkeypatch, handler)
    async with _plain_client(app) as plain:
        response = await plain.get("/v1/governance/proposals")
    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthorized"


async def test_grant_alone_does_not_bypass_owner_guard(
    api, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, _c, app = api

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        return httpx.Response(200, json={"proposals": []})

    _install_stub(monkeypatch, handler)
    async with _plain_client(app) as plain:
        response = await plain.get("/v1/governance/proposals", headers={"X-Agency-Grant": GRANT})
    assert response.status_code == 401, response.text
    assert response.json()["code"] == "unauthorized"


async def test_other_v1_paths_are_not_proxied(api, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _c, _app = api
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.path)
        return httpx.Response(200, json={"ok": True})

    _install_stub(monkeypatch, handler)
    for method, path in (
        ("GET", "/v1/agents"),
        ("GET", "/v1/health"),
        ("POST", "/v1/governance/propose"),
    ):
        response = await client.request(method, path)
        assert response.status_code == 404, (method, path, response.text)
    # Wrong method on an allowlisted path: FastAPI 405, still never proxied.
    response = await client.get("/v1/governance/ballot")
    assert response.status_code == 405, response.text
    assert hits == []
