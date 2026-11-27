"""B-18 caller-auth regression: CSRF bootstrap is data-free; pilot APIs need bearer.

``/api/session`` is the pre-auth loopback bootstrap the browser needs to obtain a
CSRF token. It returns no application data and stays loopback/Origin guarded. All
operational pilot APIs still require the injected ``OwnerAuthenticator`` bearer.
"""

from __future__ import annotations

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.prototype.app import create_app

# Synthetic stand-in for the contents of the pilot's <data-dir>/owner.token.
OWNER_TOKEN = "synthetic-pilot-owner-token"
WRONG_TOKEN = "not-the-pilot-owner-token"


def _pilot_app() -> FastAPI:
    authenticator = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(OWNER_TOKEN),
    )
    return create_app(authenticator=authenticator)


async def _request(
    app: FastAPI,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, str] | None = None,
) -> Response:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        if method == "POST":
            return await client.post(path, headers=headers, json=payload)
        return await client.get(path, headers=headers)


async def test_session_bootstrap_is_data_free_without_bearer() -> None:
    response = await _request(_pilot_app(), "/api/session")
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"csrf_token"}


async def test_pilot_api_requires_bearer() -> None:
    app = _pilot_app()
    missing = await _request(app, "/api/pilot/capabilities")
    assert missing.status_code == 401, missing.text
    wrong = await _request(
        app,
        "/api/pilot/capabilities",
        headers={"Authorization": f"Bearer {WRONG_TOKEN}"},
    )
    assert wrong.status_code == 401, wrong.text


async def test_session_with_pilot_owner_token_returns_csrf() -> None:
    response = await _request(
        _pilot_app(),
        "/api/session",
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["csrf_token"]


async def test_unconfigured_app_session_still_issues_csrf() -> None:
    response = await _request(create_app(), "/api/session")
    assert response.status_code == 200, response.text
    assert response.json()["csrf_token"]


async def test_chat_stays_gated() -> None:
    configured = await _request(_pilot_app(), "/api/chat", method="POST", payload={"message": "hi"})
    assert configured.status_code == 503, configured.text

    unconfigured = await _request(
        create_app(), "/api/chat", method="POST", payload={"message": "hi"}
    )
    assert unconfigured.status_code == 403, unconfigured.text
