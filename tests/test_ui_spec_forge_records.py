"""Hermetic route tests for owner-scoped Forge production records."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import PilotError
from agency.forge.approvals import decide
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.orchestration import BlacksmithStatus, ForgeJob
from agency.forge.pipeline import ForgePipelineStore, run_pipeline
from agency.forge.reviewer import ReviewReport
from agency.forge.security_scan import SecurityReport
from agency.forge.ship import ShipReport
from agency.forge.test_runner import TestReport as ForgeTestReport
from agency.prototype import forge_api as legacy
from agency.prototype.forge_api import ForgeGateway, ForgeJobRequest
from agency.prototype.forge_api import router as legacy_router
from agency.prototype.forge_records_api import _cursor, evidence_deeplink, router
from agency.prototype.pilot import pilot_error_response

TOKEN = "SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"
OTHER_TOKEN = "SYNTHETIC_OTHER_OWNER_TOKEN_32_CHARS"
CSRF = "synthetic-csrf-token"
CHECKS = ("inspection", "tests", "review", "holdout")


class _DeliveryStore:
    def __init__(self, receipt: ShipReport | None = None) -> None:
        self.receipt = receipt

    def load(self, job_id: str) -> ShipReport | None:
        return self.receipt


def _report(report_id: str, *, holdout: str = "PASS") -> ExternalAgentReport:
    now = datetime.now(UTC)
    suffix = report_id.replace("-", "")[:8]
    return ExternalAgentReport(
        report_id=report_id,
        created_at=now,
        worktree_path="synthetic-worktree",
        branch=f"blacksmith-{suffix}-a1",
        command=("opencode", "run"),
        task="synthetic task",
        exit_code=0,
        changed_paths=("auth/login.py",),
        inspection=InspectionReport(
            report_id=f"inspection-{suffix}",
            created_at=now,
            root="synthetic-worktree",
            gate="PASS",
        ),
        security=SecurityReport(
            report_id=f"security-{suffix}",
            created_at=now,
            root="synthetic-worktree",
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
        tests=ForgeTestReport(
            report_id=f"tests-{suffix}",
            created_at=now,
            root="synthetic-worktree",
            workdir="synthetic-worktree",
            command=("pytest",),
            gate="PASS",
            language="python",
            duration_s=0.0,
        ),
        review=ReviewReport(
            report_id=f"review-{suffix}",
            created_at=now,
            root="synthetic-worktree",
            gate="PASS",
            score=5,
        ),
        holdout_gate=holdout,
        gate="PASS",
    )


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[tuple[AsyncClient, FastAPI, ForgeGateway, Path]]:
    db = tmp_path / "forge_jobs.db"
    gateway = ForgeGateway(db, tmp_path)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr(TOKEN),
    )
    app = FastAPI()
    app.state.pilot = None
    app.state.owner_authenticator = auth
    app.state.csrf_token = CSRF
    app.state.forge_db = db
    app.state.forge_repo = tmp_path
    app.state.forge_gateway = gateway
    app.include_router(router)
    app.add_exception_handler(PilotError, lambda _request, exc: pilot_error_response(exc))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        client.headers.update(
            {
                "Authorization": f"Bearer {TOKEN}",
                "X-Prototype-CSRF": CSRF,
                "Origin": "http://127.0.0.1",
            }
        )
        yield client, app, gateway, tmp_path
    gateway.close()


async def _seed(
    gateway: ForgeGateway, request_id: str, *, verdict: bool = True
) -> tuple[str, ExternalAgentReport]:
    payload = ForgeJobRequest(
        request_id=request_id,
        title="Add tested login guard",
        task="Add one tested line.",
        language="python",
        acceptance=["tests pass"],
        test_paths=["tests/test_login.py"],
    )
    view, _ = gateway.submit(request_id=request_id, fingerprint=f"f{request_id}", payload=payload)
    job_id = str(view["job_id"])
    stored = ForgeJob.model_validate(gateway.get(job_id))
    claimed = gateway._ops._claim_job(stored)
    assert claimed is not None
    report = _report(f"report-{request_id}")
    if verdict:
        gateway._reports.save(report)
        saved = gateway._ops.record_verdict(
            job_id,
            report,
            lease_gen=claimed.lease_gen,
            attempt=claimed.attempts,
            owner=claimed.lease_owner,
        )
        assert saved is not None
    return job_id, report


async def test_real_job_attempt_checks_and_scoped_evidence(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, app, gateway, tmp_path = api
    job_id, report = await _seed(gateway, "job-one")
    job = ForgeJob.model_validate(gateway.get(job_id))
    assert report.tests is not None and report.review is not None

    response = await client.get(f"/api/pilot/forge/jobs/{job_id}/attempts/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "job_id",
        "attempt",
        "state",
        "stage",
        "stage_label",
        "worker",
        "candidate_sha",
        "evidence_id",
        "result_ref",
        "outcome",
        "worktree_ref",
        "timeline",
        "checks",
        "caveats",
    }
    assert body["job_id"] == job_id
    assert body["attempt"] == 1
    assert body["state"] == "AWAITING_HUMAN"
    assert body["stage"] is None and body["stage_label"] == "Stage unavailable"
    assert body["worker"] == job.lease_owner and body["worker"]
    assert body["candidate_sha"] == job.artifact_sha256
    assert len(body["candidate_sha"]) == 64
    assert body["evidence_id"] == body["result_ref"] == report.report_id
    assert body["worktree_ref"] == report.branch
    assert body["outcome"]["result"] == "AWAITING_HUMAN"
    assert [row["event"] for row in body["timeline"]] == [
        "job_dispatched",
        "job_passed",
        "job_awaiting_human",
    ]
    assert [row["attempt"] for row in body["timeline"]] == [1, 1, 1]
    assert [row["kind"] for row in body["checks"]] == list(CHECKS)
    assert {row["result"] for row in body["checks"]} == {"PASS"}
    assert all(row["sha256"] == job.artifact_sha256 for row in body["checks"])
    assert all(row["result_label"] == "Passed" for row in body["checks"])
    evidence_ids = [row["evidence_id"] for row in body["checks"]]
    assert evidence_ids == [
        report.inspection.report_id,
        report.tests.report_id,
        report.review.report_id,
        report.report_id,
    ]
    assert all(row["result_ref"] == row["evidence_id"] for row in body["checks"])
    for row in body["checks"]:
        assert row["link"] == evidence_deeplink(job_id, row["evidence_id"])
        assert row["recorded_at"]
    assert str(tmp_path) not in response.text
    assert "synthetic-worktree" not in response.text

    for evidence_id, expected_kind in (
        (report.inspection.report_id, "inspection"),
        (report.tests.report_id, "tests"),
        (report.review.report_id, "review"),
        (report.report_id, "agent_run"),
        (report.report_id, "capture"),
    ):
        resolved = await client.get(f"/api/pilot/forge/evidence/{evidence_id}?job_id={job_id}")
        assert resolved.status_code == 200, resolved.text
        body = resolved.json()
        assert body["evidence"]["kind"] in (expected_kind, "capture")
        assert body["result_ref"] == evidence_id
        assert body["link"] == evidence_deeplink(job_id, evidence_id)
    assert app.state.forge_gateway is gateway


async def test_pipeline_verdict_evidence_lists_missing_checks(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, _app, gateway, tmp_path = api
    job_id, _ = await _seed(gateway, "job-pipeline")
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    store = ForgePipelineStore(str(tmp_path / "forge_jobs.db"))
    try:
        pipeline = run_pipeline(
            tmp_path, ["ok.py"], run_tests_flag=False, run_review_flag=False, store=store
        )
    finally:
        store.close()

    response = await client.get(f"/api/pilot/forge/evidence/{pipeline.report_id}?job_id={job_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    evidence = body["evidence"]
    assert evidence["kind"] == "pipeline"
    assert evidence["report_id"] == pipeline.report_id
    assert evidence["gate"] == "PASS"
    # A diagnostic run is available, and what it did not run stays explicit.
    assert evidence["checks"]["tests"] == "not_run"
    assert evidence["checks"]["review"] == "not_run"
    assert evidence["missing_evidence"] == ["tests", "review"]
    assert "release_not_authorized" in evidence["caveats"]
    assert body["result_ref"] == pipeline.report_id
    assert body["link"] == evidence_deeplink(job_id, pipeline.report_id)


async def test_no_evidence_state_is_honest(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, _app, gateway, _tmp_path = api
    job_id, _ = await _seed(gateway, "job-two", verdict=False)

    response = await client.get(f"/api/pilot/forge/jobs/{job_id}/attempts/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] is None
    assert body["worktree_ref"] is None
    assert body["candidate_sha"] == ""
    assert [row["kind"] for row in body["checks"]] == list(CHECKS)
    assert {row["result"] for row in body["checks"]} == {"NO_EVIDENCE_AVAILABLE"}
    assert {row["result_label"] for row in body["checks"]} == {"No evidence available"}
    assert all(
        row["evidence_id"] is None
        and row["result_ref"] is None
        and row["link"] is None
        and row["recorded_at"] is None
        for row in body["checks"]
    )
    missing = await client.get(f"/api/pilot/forge/evidence/not-recorded?job_id={job_id}")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"


async def test_denied_review_is_a_record_not_an_authority(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, _app, gateway, _tmp_path = api
    job_id, _report_record = await _seed(gateway, "job-three")
    record = decide(gateway._ops, job_id, "owner", "reject")
    assert record.decision == "reject"

    response = await client.get(f"/api/pilot/forge/jobs/{job_id}/approval")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"job_id", "available", "reason", "record"}
    assert body["available"] is False
    assert body["reason"] == "approval_service_absent"
    assert body["job_id"] == job_id
    assert body["record"]["actor"] == "owner"
    assert body["record"]["result"] == "rejected"
    assert body["record"]["scope"] == {
        "kind": "forge_job",
        "job_id": job_id,
        "required_human_gates": ["auth"],
    }
    assert body["record"]["binding"]["report_id"] == "report-job-three"
    assert record.job_id == job_id
    assert body["record"]["evidence_id"]
    assert body["record"]["link"].startswith("/forge?job=")
    assert body["record"]["recorded_at"]


async def test_gate_pass_keeps_approval_and_delivery_separate(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, _app, gateway, _tmp_path = api
    job_id, _report_record = await _seed(gateway, "job-four")
    job = ForgeJob.model_validate(gateway.get(job_id))
    assert job.gate == "PASS"

    approval = await client.get(f"/api/pilot/forge/jobs/{job_id}/approval")
    assert approval.status_code == 200, approval.text
    assert approval.json() == {
        "job_id": job_id,
        "available": False,
        "reason": "approval_service_absent",
        "record": None,
    }
    delivery = await client.get(f"/api/pilot/forge/jobs/{job_id}/delivery")
    assert delivery.status_code == 200, delivery.text
    assert delivery.json() == {
        "job_id": job_id,
        "available": False,
        "reason": "delivery_service_absent",
        "receipt": None,
    }
    ship_route = await client.post(f"/api/pilot/forge/jobs/{job_id}/delivery", json={})
    assert ship_route.status_code == 405


async def test_delivery_receipt_projection_when_a_service_exists(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, app, gateway, _tmp_path = api
    job_id, report = await _seed(gateway, "job-five")
    now = datetime.now(UTC)
    receipt = ShipReport(
        report_id="ship-five",
        created_at=now,
        root="synthetic-worktree",
        main_repo="synthetic-repo",
        worktree_root="synthetic-worktree",
        source_branch=report.branch,
        target_branch="main",
        gate="PASS",
        merged=True,
    )
    app.state.forge_delivery_store = _DeliveryStore(receipt)

    response = await client.get(f"/api/pilot/forge/jobs/{job_id}/delivery")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True and body["reason"] is None
    assert body["receipt"]["scope"] == {"kind": "forge_job", "job_id": job_id}
    assert body["receipt"]["result"] == "PASS"
    assert body["receipt"]["destination"] == "main"
    assert body["receipt"]["actor"] is None
    assert body["receipt"]["result_ref"] == body["receipt"]["evidence_id"] == "ship-five"
    assert body["receipt"]["link"] == evidence_deeplink(job_id, "ship-five")
    assert body["receipt"]["binding"]["candidate_sha"]
    assert body["receipt"]["recorded_at"]


async def test_history_pagination_and_cursor_scope(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, app, gateway, _tmp_path = api
    for request_id in ("job-a", "job-b", "job-c"):
        await _seed(gateway, request_id, verdict=False)

    first = await client.get("/api/pilot/forge/jobs?limit=2")
    assert first.status_code == 200, first.text
    page1 = first.json()
    assert set(page1) == {"jobs", "next_cursor"}
    assert len(page1["jobs"]) == 2
    assert isinstance(page1["next_cursor"], str)
    assert [row["state"] for row in page1["jobs"]] == ["DISPATCHED", "DISPATCHED"]
    assert all(row["stage"] is None for row in page1["jobs"])
    assert all(row["stage_label"] == "Stage unavailable" for row in page1["jobs"])
    assert all("repo" not in row and "failure_detail" not in row for row in page1["jobs"])
    assert all("changed_paths" not in row for row in page1["jobs"])
    assert all(row["attempts"] == 1 for row in page1["jobs"])

    second = await client.get(f"/api/pilot/forge/jobs?limit=2&cursor={page1['next_cursor']}")
    assert second.status_code == 200, second.text
    page2 = second.json()
    assert page2["next_cursor"] is None
    assert len(page2["jobs"]) == 1
    ids1 = {row["job_id"] for row in page1["jobs"]}
    ids2 = {row["job_id"] for row in page2["jobs"]}
    assert not ids1 & ids2
    assert len(ids1 | ids2) == 3

    token = page1["next_cursor"]
    middle = len(token) // 2
    forged = token[:middle] + ("A" if token[middle] != "A" else "B") + token[middle + 1 :]
    rejected = await client.get(f"/api/pilot/forge/jobs?cursor={forged}")
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "invalid_request"
    foreign = _cursor(app.state.forge_records_secret, "other-owner", 1)
    foreign_response = await client.get(f"/api/pilot/forge/jobs?cursor={foreign}")
    assert foreign_response.status_code == 422
    for query in ("limit=0", "limit=101", "limit=x", "limit=1&limit=2", "cursor=a&cursor=b"):
        bad = await client.get(f"/api/pilot/forge/jobs?{query}")
        assert bad.status_code == 422, (query, bad.text)


async def test_forge_jobs_empty_cursor_is_first_page(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    """B4 (RED): the Forge page's first load sends ``cursor=`` (empty).

    An empty cursor must mean first page (200), not 422.
    """
    client, _app, gateway, _tmp_path = api
    job_id, _report = await _seed(gateway, "job-empty-cursor", verdict=False)

    response = await client.get("/api/pilot/forge/jobs?cursor=&limit=50")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"jobs", "next_cursor"}
    assert isinstance(body["jobs"], list)
    assert [row["job_id"] for row in body["jobs"]] == [job_id]


async def test_auth_scope_and_missing_resources(
    api: tuple[AsyncClient, FastAPI, ForgeGateway, Path],
) -> None:
    client, _app, gateway, _tmp_path = api
    job_id, _ = await _seed(gateway, "job-six")
    paths = (
        "/api/pilot/forge/jobs",
        f"/api/pilot/forge/jobs/{job_id}/attempts/1",
        f"/api/pilot/forge/jobs/{job_id}/approval",
        f"/api/pilot/forge/jobs/{job_id}/delivery",
        f"/api/pilot/forge/evidence/anything?job_id={job_id}",
    )
    client.headers.pop("Authorization")
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 401, response.text
        assert response.json()["code"] == "unauthorized"
    client.headers["Authorization"] = f"Bearer {OTHER_TOKEN}"
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 401, response.text
    client.headers["Authorization"] = f"Bearer {TOKEN}"

    for path in paths:
        response = await client.get(path, headers={"Origin": "http://evil.invalid"})
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "forbidden"

    for path in (
        "/api/pilot/forge/jobs/missing/attempts/1",
        "/api/pilot/forge/jobs/missing/approval",
        "/api/pilot/forge/jobs/missing/delivery",
        f"/api/pilot/forge/jobs/{job_id}/attempts/2",
        f"/api/pilot/forge/jobs/{job_id}/attempts/0",
        f"/api/pilot/forge/jobs/{job_id}/attempts/x",
        f"/api/pilot/forge/evidence/unknown-evidence-id?job_id={job_id}",
    ):
        response = await client.get(path)
        assert response.status_code == 404, (path, response.text)
        assert response.json()["code"] == "not_found"


def test_legacy_surface_and_no_write_actions_are_preserved() -> None:
    legacy_routes = {
        (getattr(route, "path", ""), tuple(sorted(getattr(route, "methods", ()))))
        for route in legacy_router.routes
    }
    assert legacy_routes == {
        ("/api/pilot/forge/status", ("GET",)),
        ("/api/pilot/forge/metrics", ("GET",)),
        ("/api/pilot/forge/dispatch", ("GET",)),
        ("/api/pilot/forge/dispatch", ("POST",)),
        ("/api/pilot/forge/jobs", ("POST",)),
        ("/api/pilot/forge/jobs/{job_id}", ("GET",)),
    }
    assert "recent" in BlacksmithStatus.model_fields
    status = BlacksmithStatus(total=1, recent=(ForgeJob(job_id="j", title="t"),))
    safe = legacy._safe_status(status)
    assert safe["recent"][0]["job_id"] == "j"
    assert "repo" not in safe["recent"][0]
    assert all("POST" not in getattr(route, "methods", ()) for route in router.routes)
