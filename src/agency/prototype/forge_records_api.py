"""Owner-scoped Forge production records over the existing Forge stores.

Read-only projections: job history, exact attempts, recorded approvals, and
delivery receipts. Every field comes from a persisted Forge job, event,
evidence, or report record. No gate pass is promoted into an approval or a
delivery receipt, and no ship action is exposed here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agency.admission.models import OwnerPrincipal, PilotError
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.human_gates import required_human_gates
from agency.forge.orchestration import ForgeJob
from agency.forge.repository_map import normalize_graph
from agency.forge.repository_map_jobs import FORGE_WORKSPACE_ID, map_scope_for
from agency.prototype import repository_map_view as map_view
from agency.prototype.forge_api import ForgeGateway, _call
from agency.prototype.owner_guard import guard_owner_request

router = APIRouter(prefix="/api/pilot/forge", tags=["owner-forge-records"])

_CHECKS = ("inspection", "tests", "review", "holdout")
_LABELS = {
    "PASS": "Passed",
    "FAIL": "Failed",
    "NOT_RUN": "Not run",
    "NO_EVIDENCE_AVAILABLE": "No evidence available",
    "AWAITING_HUMAN": "Needs review",
    "BLOCKED": "Blocked",
    "UNCERTAIN": "Uncertain",
    "REJECTED": "Rejected",
}
_TERMINAL = {
    "job_passed": "PASS",
    "job_failed": "FAIL",
    "job_awaiting_human": "AWAITING_HUMAN",
    "job_blocked": "BLOCKED",
    "job_uncertain": "UNCERTAIN",
    "human_rejection": "REJECTED",
}
_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,127}\Z")
_ACTOR_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}\Z")
_ATTEMPT_RE = re.compile(r"\battempt\s+([0-9]{1,3})\b")
_CURSOR_SCOPE = "forge_jobs"
_MAP_REASONS = {
    "unavailable": "map_not_ready",
    "building": "map_building",
    "failed": "map_failed",
}
_MAP_QUERY_NAMES = ("view", "query", "node", "depth")
_SECRET_LOCK = threading.Lock()


def evidence_deeplink(job_id: str, evidence_id: str) -> str:
    """Stable UI link to a server evidence ID on the owning Forge job."""
    if not _ID_RE.fullmatch(job_id) or not _ID_RE.fullmatch(evidence_id):
        raise PilotError("invalid_request")
    return "/forge?job=" + quote(job_id, safe="") + "&evidence=" + quote(evidence_id, safe="")


async def _owner(request: Request) -> OwnerPrincipal:
    principal, _ = await guard_owner_request(
        request,
        getattr(request.app.state, "owner_authenticator", None),
        csrf_token=None,
        write=False,
    )
    return principal


def _secret(request: Request) -> str:
    with _SECRET_LOCK:
        value = getattr(request.app.state, "forge_records_secret", None)
        if not isinstance(value, str) or not value:
            value = secrets.token_urlsafe(32)
            request.app.state.forge_records_secret = value
        return value


def _cursor(secret: str, owner_id: str, rowid: int) -> str:
    payload = f"{_CURSOR_SCOPE}|{owner_id}|{rowid}".encode()
    mac = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(payload + mac).decode("ascii").rstrip("=")


def _anchor(secret: str, owner_id: str, cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        if len(cursor) > 256 or len(raw) <= 16:
            raise ValueError
        payload, mac = raw[:-16], raw[-16:]
        expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            raise ValueError
        scope, owner, value = payload.decode("utf-8").split("|", 2)
        if scope != _CURSOR_SCOPE or owner != owner_id or not value.isdigit():
            raise ValueError
        return int(value)
    except (ValueError, UnicodeError, TypeError):
        raise PilotError("invalid_request") from None


def _page(request: Request) -> tuple[int, str | None]:
    limits = request.query_params.getlist("limit")
    cursors = request.query_params.getlist("cursor")
    if len(limits) > 1 or len(cursors) > 1:
        raise PilotError("invalid_request")
    raw = limits[0] if limits else "20"
    if re.fullmatch(r"[0-9]{1,3}", raw) is None or not 1 <= int(raw) <= 100:
        raise PilotError("invalid_request")
    return int(raw), cursors[0] if cursors and cursors[0] else None


def _resource_id(value: str) -> str:
    if not _ID_RE.fullmatch(value):
        raise PilotError("not_found")
    return value


def _safe_id(value: object) -> str | None:
    text = value if isinstance(value, str) else ""
    return text if _ID_RE.fullmatch(text) else None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _job_view(job: ForgeJob) -> dict[str, Any]:
    return {
        "job_id": job.job_id,
        "title": job.title,
        "state": job.state.value,
        "stage": None,
        "stage_label": "Stage unavailable",
        "worker": job.lease_owner,
        "candidate_sha": job.artifact_sha256,
        "attempts": job.attempts,
        "report_id": job.report_id,
        "evidence_id": _safe_id(job.report_id),
        "gate": job.gate,
        "scope": job.scope,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }


def _check(
    job_id: str,
    kind: str,
    result: str,
    sha256: str | None,
    recorded_at: str | None,
    evidence_id: str | None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "result": result,
        "result_label": _LABELS.get(result, result),
        "sha256": sha256,
        "recorded_at": recorded_at,
        "evidence_id": evidence_id,
        "result_ref": evidence_id,
        "link": evidence_deeplink(job_id, evidence_id) if evidence_id else None,
    }


def _checks(job: ForgeJob, report: ExternalAgentReport | None) -> list[dict[str, Any]]:
    sha = job.artifact_sha256 or None
    if report is None:
        return [
            _check(job.job_id, kind, "NO_EVIDENCE_AVAILABLE", None, None, None) for kind in _CHECKS
        ]
    tests = report.tests
    review = report.review
    return [
        _check(
            job.job_id,
            "inspection",
            str(report.inspection.gate),
            sha,
            _iso(report.inspection.created_at),
            _safe_id(report.inspection.report_id),
        ),
        _check(
            job.job_id,
            "tests",
            str(tests.gate) if tests is not None else "NOT_RUN",
            sha,
            _iso(tests.created_at) if tests is not None else None,
            _safe_id(tests.report_id) if tests is not None else None,
        ),
        _check(
            job.job_id,
            "review",
            str(review.gate) if review is not None else "NOT_RUN",
            sha,
            _iso(review.created_at) if review is not None else None,
            _safe_id(review.report_id) if review is not None else None,
        ),
        _check(
            job.job_id,
            "holdout",
            str(report.holdout_gate) if report.holdout_gate else "NOT_RUN",
            sha,
            _iso(report.created_at) if report.holdout_gate else None,
            _safe_id(report.report_id) if report.holdout_gate else None,
        ),
    ]


def _worktree_ref(report: ExternalAgentReport | None) -> str | None:
    if report is None or report.isolation_violations or not report.policy_allowed:
        return None
    branch = report.branch
    return branch if _REF_RE.fullmatch(branch) else None


def _attempt_window(
    events: list[dict[str, Any]], attempt: int, job: ForgeJob
) -> list[dict[str, Any]]:
    starts: dict[int, int] = {}
    for index, event in enumerate(events):
        if event["event"] != "job_dispatched":
            continue
        match = _ATTEMPT_RE.search(str(event["detail"]))
        if match is not None:
            starts[int(match.group(1))] = index
    if attempt in starts:
        start = starts[attempt]
        later = [index for index in starts.values() if index > start]
        end = min(later) if later else len(events)
        return events[start:end]
    if attempt == job.attempts and job.attempts > 0:
        return list(events)
    return []


def _timeline(window: list[dict[str, Any]], attempt: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in window:
        match = (
            _ATTEMPT_RE.search(str(event["detail"])) if event["event"] == "job_dispatched" else None
        )
        rows.append(
            {
                "sequence": event["seq"],
                "event": event["event"],
                "from_state": event["from_state"],
                "to_state": event["to_state"],
                "at": event["at"],
                "attempt": int(match.group(1)) if match else attempt,
            }
        )
    return rows


def _outcome(window: list[dict[str, Any]]) -> dict[str, Any] | None:
    for event in reversed(window):
        result = _TERMINAL.get(str(event["event"]))
        if result is not None:
            return {
                "event": event["event"],
                "result": result,
                "result_label": _LABELS.get(result, result),
                "recorded_at": event["at"],
            }
    return None


def _map_enabled(request: Request) -> bool:
    """The map is opt-in; legacy attempts keep their exact shape when it is off."""
    return getattr(request.app.state, "forge_repository_map_enabled", False) is True


def _map_summary(gateway: ForgeGateway, job: ForgeJob, attempt: int) -> dict[str, dict[str, Any]]:
    workspace_id, repo_id = map_scope_for(job.repo)
    summary: dict[str, dict[str, Any]] = {}
    for kind in ("base", "candidate"):
        try:
            status = gateway.repository_map().status(
                workspace_id,
                repo_id,
                job.job_id,
                attempt,
                kind,
                lease_generation=job.lease_gen,
            )
            reason = None if status == "ready" else _MAP_REASONS.get(status, "map_not_ready")
        except Exception:  # noqa: BLE001 - an unavailable map store is data, not a traceback.
            status, reason = "unavailable", "map_service_unavailable"
        summary[kind] = {"status": status, "reason": reason}
    return summary


def _map_response(
    gateway: ForgeGateway,
    job: ForgeJob,
    attempt: int,
    kind: str,
    query: str | None,
    node: str | None,
    depth: int,
    *,
    enabled: bool,
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "job_id": job.job_id,
        "attempt": attempt,
        "view": kind,
        "status": "unavailable",
        "reason": "map_not_enabled",
        "snapshot": None,
        "results": [],
        "edges": [],
        "truncated": False,
    }
    if not enabled:
        return base
    workspace_id, repo_id = map_scope_for(job.repo)
    try:
        store = gateway.repository_map()
        status = store.status(
            workspace_id,
            repo_id,
            job.job_id,
            attempt,
            kind,
            lease_generation=job.lease_gen,
        )
    except Exception:  # noqa: BLE001 - never echo an unavailable store's error text.
        return {**base, "reason": "map_service_unavailable"}
    if status != "ready":
        return {
            **base,
            "status": status,
            "reason": _MAP_REASONS.get(status, "map_not_ready"),
        }
    pair = store.get(
        workspace_id,
        repo_id,
        job.job_id,
        attempt,
        kind,
        lease_generation=job.lease_gen,
    )
    if pair is None:
        return {**base, "reason": "map_not_ready"}
    snapshot, data = pair
    # Access control lives at the owner-gated route and the job lookup above;
    # this check only rejects a snapshot forged under a different store scope.
    if snapshot.workspace_id != FORGE_WORKSPACE_ID:
        raise PilotError("forbidden")
    if (
        snapshot.repo_id != repo_id
        or snapshot.job_id != job.job_id
        or snapshot.attempt != attempt
        or snapshot.kind != kind
    ):
        raise PilotError("not_found")
    try:
        # The producer persists raw extractor bytes and raw-decodes them; a
        # strict json.loads would reject the legitimate trailing upstream bytes.
        payload, _ = json.JSONDecoder().raw_decode(data.decode("utf-8", "replace").lstrip())
        normalized = normalize_graph(payload, pinned_version=snapshot.extractor_version)
        projected = map_view.project(normalized, query=query, node=node, depth=depth)
        identity = map_view.snapshot_view(snapshot.model_dump())
    except Exception:  # noqa: BLE001 - malformed stored data is an honest failure.
        return {**base, "status": "failed", "reason": "map_data_unreadable"}
    return {**base, "status": "ready", "reason": None, "snapshot": identity, **projected}


def _attempt_bundle(
    gateway: ForgeGateway,
    job: ForgeJob,
    attempt: int,
    *,
    request: Request | None = None,
) -> dict[str, Any]:
    report_id = job.report_id
    report = gateway.external_report(report_id) if report_id else None
    window = _attempt_window(gateway.events(job.job_id), attempt, job)
    evidence_id = _safe_id(report_id)
    body = {
        "job_id": job.job_id,
        "attempt": attempt,
        "state": job.state.value,
        "stage": None,
        "stage_label": "Stage unavailable",
        "worker": job.lease_owner,
        "candidate_sha": job.artifact_sha256,
        "evidence_id": evidence_id,
        "result_ref": evidence_id,
        "outcome": _outcome(window),
        "worktree_ref": _worktree_ref(report),
        "timeline": _timeline(window, attempt),
        "checks": _checks(job, report),
        "caveats": ["stage_events_unavailable", "no_release_authorization"],
    }
    if request is not None and _map_enabled(request):
        body["repository_map"] = _map_summary(gateway, job, attempt)
    return body


def _actor(detail: object) -> str | None:
    match = re.search(r"(?:^|;)\s*approver=([^;]{1,64})", str(detail))
    if match is None:
        return None
    actor = match.group(1).strip()
    return actor if _ACTOR_RE.fullmatch(actor) else None


def _binding(job: ForgeJob) -> dict[str, Any]:
    return {
        "report_id": _safe_id(job.report_id),
        "candidate_sha": job.artifact_sha256 or None,
        "contract_sha256": job.contract_sha256 or None,
        "merge_report_id": _safe_id(job.merge_report_id),
    }


def _approval_view(gateway: ForgeGateway, job: ForgeJob) -> dict[str, Any]:
    record: dict[str, Any] | None = None
    for event in reversed(gateway.events(job.job_id)):
        name = str(event["event"])
        if name not in ("human_approval", "human_rejection"):
            continue
        result = "approved" if name == "human_approval" else "rejected"
        evidence_id = _safe_id(job.report_id)
        record = {
            "scope": {
                "kind": "forge_job",
                "job_id": job.job_id,
                "required_human_gates": list(required_human_gates(job.changed_paths)),
            },
            "actor": _actor(event["detail"]),
            "result": result,
            "binding": _binding(job),
            "evidence_id": evidence_id,
            "result_ref": evidence_id,
            "link": evidence_deeplink(job.job_id, evidence_id) if evidence_id else None,
            "recorded_at": event["at"],
        }
        break
    return {
        "job_id": job.job_id,
        "available": False,
        "reason": "approval_service_absent",
        "record": record,
    }


def _value(raw: Any, name: str) -> Any:
    if isinstance(raw, dict):
        return raw.get(name)
    return getattr(raw, name, None)


def _delivery_view(request: Request, job: ForgeJob) -> dict[str, Any]:
    unavailable = {"job_id": job.job_id, "available": False, "receipt": None}
    store = getattr(request.app.state, "forge_delivery_store", None)
    if store is None or not callable(getattr(store, "load", None)):
        return {**unavailable, "reason": "delivery_service_absent"}
    try:
        raw = store.load(job.job_id)
    except Exception:  # noqa: BLE001 - an unavailable service is data, not a traceback.
        return {**unavailable, "reason": "delivery_service_unavailable"}
    if raw is None:
        return {"job_id": job.job_id, "available": True, "reason": None, "receipt": None}
    report_id = _value(raw, "report_id") or _value(raw, "evidence_id")
    evidence_id = _safe_id(report_id)
    gate = _value(raw, "gate") or _value(raw, "result")
    result = str(gate).upper() if gate is not None else None
    if result is not None and re.fullmatch(r"[A-Z]{3,16}", result) is None:
        result = None
    destination = _value(raw, "destination") or _value(raw, "target_branch")
    destination_text = destination if isinstance(destination, str) else ""
    actor = _value(raw, "actor") or _value(raw, "approver")
    actor_text = actor if isinstance(actor, str) else ""
    recorded = _value(raw, "created_at") or _value(raw, "at")
    if isinstance(recorded, datetime):
        recorded_text = _iso(recorded) or ""
    else:
        recorded_text = recorded if isinstance(recorded, str) else ""
    receipt = {
        "scope": {"kind": "forge_job", "job_id": job.job_id},
        "actor": actor_text if _ACTOR_RE.fullmatch(actor_text) else None,
        "result": result,
        "binding": _binding(job),
        "destination": destination_text if _REF_RE.fullmatch(destination_text) else None,
        "evidence_id": evidence_id,
        "result_ref": evidence_id,
        "link": evidence_deeplink(job.job_id, evidence_id) if evidence_id else None,
        "recorded_at": recorded_text[:64] or None,
    }
    return {"job_id": job.job_id, "available": True, "reason": None, "receipt": receipt}


def _evidence_view(gateway: ForgeGateway, job: ForgeJob, evidence_id: str) -> dict[str, Any] | None:
    report_id = job.report_id
    evidence = gateway.evidence(report_id) if report_id else None
    if evidence is not None and evidence_id == evidence.report_id:
        view = {
            "report_id": evidence.report_id,
            "created_at": _iso(evidence.created_at),
            "gate": evidence.gate,
            "returncode": evidence.returncode,
            "contract_sha256": evidence.contract_sha256,
            "caveats": list(evidence.caveats),
        }
        return {"kind": "capture", **view}
    report = gateway.external_report(report_id) if report_id else None
    if report is not None:
        if evidence_id == report.report_id:
            return {
                "kind": "agent_run",
                "report_id": report.report_id,
                "created_at": _iso(report.created_at),
                "gate": report.gate,
                "role": report.role,
                "route": report.route,
                "candidate_sha": job.artifact_sha256,
            }
        if evidence_id == report.inspection.report_id:
            return {
                "kind": "inspection",
                "report_id": report.inspection.report_id,
                "created_at": _iso(report.inspection.created_at),
                "gate": report.inspection.gate,
                "candidate_sha": job.artifact_sha256,
            }
        if report.tests is not None and evidence_id == report.tests.report_id:
            return {
                "kind": "tests",
                "report_id": report.tests.report_id,
                "created_at": _iso(report.tests.created_at),
                "gate": report.tests.gate,
                "language": report.tests.language,
                "candidate_sha": job.artifact_sha256,
            }
        if report.review is not None and evidence_id == report.review.report_id:
            return {
                "kind": "review",
                "report_id": report.review.report_id,
                "created_at": _iso(report.review.created_at),
                "gate": report.review.gate,
                "reviewed_sha": report.review.reviewed_sha,
                "candidate_sha": job.artifact_sha256,
            }
    pipeline = gateway.pipeline_report(evidence_id)
    if pipeline is not None:
        return {
            "kind": "pipeline",
            "report_id": pipeline.report_id,
            "created_at": _iso(pipeline.created_at),
            "gate": pipeline.gate,
            "checks": pipeline.checks,
            "missing_evidence": list(pipeline.missing_evidence),
            "caveats": list(pipeline.caveats),
        }
    merge_id = job.merge_report_id
    merge = gateway.merge_report(merge_id) if merge_id else None
    if merge is not None and evidence_id == merge.report_id:
        return {
            "kind": "merge_queue",
            "report_id": merge.report_id,
            "created_at": _iso(merge.created_at),
            "merge_allowed": merge.merge_allowed,
            "sealed": merge.plan.sealed,
        }
    return None


@router.get("/jobs")
async def list_forge_jobs(request: Request) -> JSONResponse:
    principal = await _owner(request)
    limit, cursor = _page(request)
    secret = _secret(request)
    anchor = _anchor(secret, principal.owner_id, cursor) if cursor is not None else None
    page, more = _call(request, lambda gateway: gateway.list_jobs(anchor, limit))
    jobs = [_job_view(job) for job, _rowid in page]
    next_cursor = _cursor(secret, principal.owner_id, page[-1][1]) if more and page else None
    return JSONResponse(content={"jobs": jobs, "next_cursor": next_cursor})


@router.get("/jobs/{job_id}/attempts/{attempt}")
async def forge_attempt(request: Request, job_id: str, attempt: str) -> JSONResponse:
    await _owner(request)
    _resource_id(job_id)
    if re.fullmatch(r"[0-9]{1,3}", attempt) is None or int(attempt) < 1:
        raise PilotError("not_found")
    number = int(attempt)
    job = _call(request, lambda gateway: gateway.raw_job(job_id))
    if number > job.attempts:
        raise PilotError("not_found")
    body = _call(
        request,
        lambda gateway: _attempt_bundle(gateway, job, number, request=request),
    )
    return JSONResponse(content=body)


@router.get("/jobs/{job_id}/attempts/{attempt}/repository-map")
async def forge_repository_map(request: Request, job_id: str, attempt: str) -> JSONResponse:
    await _owner(request)
    _resource_id(job_id)
    for name in _MAP_QUERY_NAMES:
        if len(request.query_params.getlist(name)) > 1:
            raise PilotError("invalid_request")
    try:
        kind = map_view.parse_view(request.query_params.get("view"))
        query = map_view.parse_query(request.query_params.get("query"))
        node = map_view.parse_node(request.query_params.get("node"))
        depth = map_view.parse_depth(request.query_params.get("depth"))
    except map_view.MapProjectionError:
        raise PilotError("invalid_request") from None
    if re.fullmatch(r"[0-9]{1,3}", attempt) is None or int(attempt) < 1:
        raise PilotError("not_found")
    number = int(attempt)
    job = _call(request, lambda gateway: gateway.raw_job(job_id))
    if number > job.attempts:
        raise PilotError("not_found")
    body = _call(
        request,
        lambda gateway: _map_response(
            gateway,
            job,
            number,
            kind,
            query,
            node,
            depth,
            enabled=_map_enabled(request),
        ),
    )
    return JSONResponse(content=body)


@router.get("/jobs/{job_id}/approval")
async def forge_approval(request: Request, job_id: str) -> JSONResponse:
    await _owner(request)
    _resource_id(job_id)
    job = _call(request, lambda gateway: gateway.raw_job(job_id))
    body = _call(request, lambda gateway: _approval_view(gateway, job))
    return JSONResponse(content=body)


@router.get("/jobs/{job_id}/delivery")
async def forge_delivery(request: Request, job_id: str) -> JSONResponse:
    await _owner(request)
    _resource_id(job_id)
    job = _call(request, lambda gateway: gateway.raw_job(job_id))
    body = _call(request, lambda gateway: _delivery_view(request, job))
    return JSONResponse(content=body)


@router.get("/evidence/{evidence_id}")
async def forge_evidence(request: Request, evidence_id: str) -> JSONResponse:
    await _owner(request)
    _resource_id(evidence_id)
    job_ids = request.query_params.getlist("job_id")
    if len(job_ids) != 1 or not _ID_RE.fullmatch(job_ids[0]):
        raise PilotError("invalid_request")
    job_id = job_ids[0]

    def resolve(gateway: ForgeGateway) -> dict[str, Any] | None:
        job = gateway.raw_job(job_id)
        view = _evidence_view(gateway, job, evidence_id)
        if view is None:
            return None
        return {
            "evidence": {"job_id": job_id, **view},
            "result_ref": evidence_id,
            "link": evidence_deeplink(job_id, evidence_id),
        }

    body = _call(request, resolve)
    if body is None:
        raise PilotError("not_found")
    return JSONResponse(content=body)


__all__ = ["evidence_deeplink", "router"]
