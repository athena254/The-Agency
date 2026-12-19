"""T09 submit-once tests: cancel, double Enter, lost response, restart, receipts.

The API and ledger fakes are idempotent like the real Forge admission: one
job per request ID. No server, model or file is involved.
"""

from __future__ import annotations

import asyncio

import pytest

from agency.ui.screens.forge_draft import ForgeDraft
from agency.ui.screens.forge_submit import (
    AmbiguousSubmission,
    ChangedPayload,
    FakeForgeApi,
    FakeLedger,
    ForgeSubmitter,
    ReceiptMismatch,
    SubmitError,
)

FIELDS = {
    "title": "Add a health probe",
    "goal": "Expose readiness",
    "scope": "src/agency/api only",
    "acceptance": "readyz returns 200 or 503",
    "tests": "unit test both branches",
    "non_goals": "no UI change",
}


def _submitter(
    *, api: FakeForgeApi | None = None, ledger: FakeLedger | None = None, request_id: str = "req-1"
) -> ForgeSubmitter:
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in FIELDS.items():
        draft.edit(name, value)
    draft.preview()
    return ForgeSubmitter(
        draft=draft,
        api=api or FakeForgeApi(),
        ledger=ledger or FakeLedger(),
        request_id=request_id,
        project="project-7",
        effective_scope="src/agency/api",
        test_paths=("tests/test_api.py",),
    )


def test_cancel_is_the_default_and_writes_nothing() -> None:
    submitter = _submitter()
    submitter.prepare()
    with pytest.raises(SubmitError, match="Cancel"):
        asyncio.run(submitter.submit())
    assert submitter.api.calls == []  # type: ignore[attr-defined]
    assert submitter.ledger.rows == {}  # type: ignore[attr-defined]


def test_rapid_double_enter_produces_one_job() -> None:
    submitter = _submitter()
    submitter.prepare()

    async def double() -> list[str]:
        first = asyncio.create_task(submitter.submit(confirmed=True))
        second = asyncio.create_task(submitter.submit(confirmed=True))
        results = await asyncio.gather(first, second, return_exceptions=True)
        return [r if isinstance(r, str) else type(r).__name__ for r in results]

    results = asyncio.run(double())
    assert set(results) == {"job-1"}  # both Enters resolve to the same job
    assert len(submitter.api.jobs) == 1  # type: ignore[attr-defined]
    assert len(submitter.api.calls) == 1  # type: ignore[attr-defined]


def test_dropped_response_then_restart_recovers_the_same_id() -> None:
    api = FakeForgeApi(drop_response_once=True)
    ledger = FakeLedger()
    submitter = _submitter(api=api, ledger=ledger)
    submitter.prepare()
    with pytest.raises(AmbiguousSubmission):
        asyncio.run(submitter.submit(confirmed=True))

    # The server accepted the job but the reply was lost. A restart reuses
    # the same request ID: the ledger (or the idempotent server) recovers it.
    restarted = _submitter(api=api, ledger=ledger)
    restarted.prepare()
    job = asyncio.run(restarted.submit(confirmed=True))
    assert job == "job-1"
    assert len(api.jobs) == 1


def test_changed_payload_after_review_conflicts() -> None:
    submitter = _submitter()
    submitter.prepare()
    submitter.draft.edit("tests", "a different test plan")
    with pytest.raises(ChangedPayload):
        asyncio.run(submitter.submit(confirmed=True))
    assert submitter.api.calls == []  # type: ignore[attr-defined]


def test_forbidden_code_scope_stays_denied_by_default() -> None:
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in FIELDS.items():
        draft.edit(name, "run the tests" if name == "scope" else value)
    draft.edit("scope", "code")
    draft.preview()
    submitter = ForgeSubmitter(draft=draft, api=FakeForgeApi(), ledger=FakeLedger(), request_id="r")
    with pytest.raises(SubmitError, match="code scope"):
        submitter.prepare()
    # A separate, explicit authorization is required - and even then the
    # payload carries only accepted fields.
    submitter.code_authorized = True
    payload = submitter.prepare()
    assert "command" not in payload and "local_path" not in payload


def test_queued_job_a_cannot_supply_bs_receipt() -> None:
    ledger = FakeLedger()
    ledger.record("req-a", "fingerprint-a", "job-a")  # A is already queued
    submitter = _submitter(ledger=ledger, request_id="req-b")
    submitter.prepare()

    class LyingApi:
        async def submit(self, request_id: str, payload: dict) -> dict:
            return {"job_id": "job-a"}  # A's receipt offered for B's request

    submitter.api = LyingApi()
    with pytest.raises(ReceiptMismatch):
        asyncio.run(submitter.submit(confirmed=True))
    assert ledger.find("req-b") is None  # nothing was bound to B


def test_consequences_show_project_scope_criteria_paths_and_effect() -> None:
    submitter = _submitter()
    shown = submitter.consequences()
    assert shown["project"] == "project-7"
    assert shown["effective_scope"] == "src/agency/api"
    assert shown["criteria"] == FIELDS["acceptance"]
    assert "tests/test_api.py" in shown["test_paths"]
    assert "no dispatch" in shown["consequence"]


def test_invented_contract_hash_is_refused() -> None:
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in FIELDS.items():
        draft.edit(name, value)
    draft.edit("non_goals", FIELDS["non_goals"])
    draft.preview()
    submitter = ForgeSubmitter(draft=draft, api=FakeForgeApi(), ledger=FakeLedger(), request_id="r")
    # A short/invented digest never passes the server's contract format.
    original = submitter.draft.preview
    submitter.draft.preview = lambda: {**original(), "contract_sha256": "deadbeef"}  # type: ignore[method-assign]
    submitter.draft._review_fingerprint = submitter.draft._fingerprint()
    with pytest.raises(SubmitError, match="contract_sha256"):
        submitter.prepare()
