"""Owner-guarded Forge API: bounded read and submit surface over BlacksmithOps."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agency.admission.models import PilotError
from agency.forge.external_agent import ExternalAgentReport, ExternalAgentStore
from agency.forge.metrics import compute_metrics
from agency.forge.orchestration import (
    BlacksmithOps,
    BlacksmithStatus,
    ForgeJob,
    derive_intake_scope,
    make_blacksmith_ops,
)
from agency.forge.promotion_ledger import PromotionLedger
from agency.forge.repository_map_jobs import store_paths
from agency.forge.repository_map_store import RepositoryMapStore
from agency.prototype.pilot import _boundary

router = APIRouter(prefix="/api/pilot/forge", tags=["owner-forge"])

_CAVEATS = ("tests_not_run", "security_review_not_run", "release_not_authorized")
_QUEUED_CAVEATS = ("queued_not_dispatched",)
_DISPATCH_CAVEATS = ("external_agent_runs", "no_ship_no_merge_no_release")
_DISPATCH_TIMEOUT_S = 1800
_SHUTDOWN_JOIN_S = 5
_DISPATCH_EXCEPTIONS = (
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RuntimeError,
    OSError,
    sqlite3.Error,
)
_SAFE_ERROR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_SENSITIVE_FIELDS = frozenset({"repo", "failure_detail", "changed_paths"})
_RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$", max_length=128)]
_BoundedText = Annotated[str, Field(max_length=1000)]
_T = TypeVar("_T")


class ForgeJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: _RequestId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    task: Annotated[str, Field(min_length=1, max_length=8000)]
    language: Annotated[str, Field(max_length=32)] = ""
    acceptance: Annotated[list[_BoundedText], Field(max_length=16)] = Field(default_factory=list)
    test_paths: Annotated[list[_BoundedText], Field(max_length=16)] = Field(default_factory=list)
    scope: Literal["docs", "code"] | None = None
    authorize_code: bool = False


class DispatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _contract_digest(
    repo: str,
    approving_owner: str,
    criteria: tuple[str, ...],
    payload: ForgeJobRequest,
) -> str:
    """The one server-side contract digest computation (authorize + verify)."""
    return hashlib.sha256(
        json.dumps(
            [repo, approving_owner, criteria, payload.model_dump(mode="json")],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def _safe_error(exc: Exception) -> str:
    name = type(exc).__name__
    return name if _SAFE_ERROR_RE.fullmatch(name) else "DispatchFailed"


def _safe_job(job: ForgeJob) -> dict[str, Any]:
    data = job.model_dump(mode="json")
    return {key: value for key, value in data.items() if key not in _SENSITIVE_FIELDS}


def _safe_status(status: BlacksmithStatus) -> dict[str, Any]:
    data = status.model_dump(mode="json")
    data["recent"] = [
        {key: value for key, value in job.items() if key not in _SENSITIVE_FIELDS}
        for job in data["recent"]
    ]
    return data


class ForgeGateway:
    def __init__(
        self,
        db: Path,
        repo: Path,
        *,
        ops: BlacksmithOps | None = None,
        promotion_ledger: PromotionLedger | None = None,
        apprentice_identity: str | None = None,
        apprentice_rung: str | None = None,
        ledger_path: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._dispatch_lock = threading.Lock()
        self._dispatch_running = False
        self._dispatch_thread: threading.Thread | None = None
        self._last: dict[str, Any] | None = None
        self._db = db
        self._repo = str(repo)
        self._closed = False
        self._ops = (
            ops
            if ops is not None
            else make_blacksmith_ops(
                str(db),
                promotion_ledger=promotion_ledger,
                apprentice_identity=apprentice_identity,
                apprentice_rung=apprentice_rung,
                ledger_path=ledger_path,
            )
        )
        self._observe_claims(self._ops)
        self._reports = ExternalAgentStore(db)
        self._map_store: RepositoryMapStore | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return _safe_status(self._ops.status())

    def metrics(self) -> dict[str, Any]:
        with self._lock:
            metrics = compute_metrics(self._db)
        return metrics.model_dump(mode="json")

    def get(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            return _safe_job(self._ops.get(job_id))

    def raw_job(self, job_id: str) -> ForgeJob:
        with self._lock:
            return self._ops.get(job_id)

    def list_jobs(self, anchor: int | None, limit: int) -> tuple[list[tuple[ForgeJob, int]], bool]:
        """Keyset page of real jobs, newest first, with a rowid cursor anchor."""
        sql = "SELECT rowid, document FROM forge_jobs"
        params: tuple[object, ...] = ()
        if anchor is not None:
            sql += " WHERE rowid < ?"
            params = (anchor,)
        sql += " ORDER BY rowid DESC LIMIT ?"
        with self._lock:
            rows = self._ops._conn.execute(sql, (*params, limit + 1)).fetchall()
        page = [(ForgeJob.model_validate_json(row[1]), int(row[0])) for row in rows[:limit]]
        return page, len(rows) > limit

    def events(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._ops._conn.execute(
                "SELECT seq, event, from_state, to_state, at, detail FROM forge_job_events"
                " WHERE job_id = ? ORDER BY seq",
                (job_id,),
            ).fetchall()
        keys = ("seq", "event", "from_state", "to_state", "at", "detail")
        return [dict(zip(keys, row)) for row in rows]

    def external_report(self, report_id: str) -> ExternalAgentReport | None:
        with self._lock:
            return self._reports.load(report_id)

    def evidence(self, report_id: str) -> Any:
        with self._lock:
            return self._ops.evidence.load(report_id)

    def merge_report(self, report_id: str) -> Any:
        with self._lock:
            return self._ops.merge_queue.load(report_id)

    def repository_map(self) -> RepositoryMapStore:
        """The Forge-owned map store for this gateway's DB and private graph dir."""
        with self._lock:
            if self._map_store is None:
                self._map_store = RepositoryMapStore(*store_paths(self._db))
            return self._map_store

    def submit(
        self,
        *,
        request_id: str,
        fingerprint: str,
        payload: ForgeJobRequest,
        scope: Literal["docs", "code"] | None = None,
        approving_owner: str = "",
        contract_sha256: str = "",
        acceptance_ids: tuple[str, ...] | list[str] = (),
    ) -> tuple[dict[str, Any], bool]:
        caller_ids = tuple(str(item).strip()[:64] for item in acceptance_ids if str(item).strip())[
            :16
        ]
        caller_contract = str(contract_sha256 or "").strip()
        if caller_contract and re.fullmatch(r"[0-9a-fA-F]{64}", caller_contract) is None:
            raise PilotError("invalid_request")
        requested_scope = scope if scope is not None else payload.scope
        derived_scope = derive_intake_scope(
            payload.title,
            payload.task,
            test_paths=tuple(payload.test_paths),
            acceptance_ids=caller_ids,
            contract_sha256=caller_contract,
        )
        # Wire trust split: a wire-supplied "docs" can never downgrade a
        # derived "code" scope. Trusted in-process BlacksmithOps.submit /
        # submit_once and the local CLI keep honoring explicit scope; this
        # wire choke point resolves the effective scope before delegating.
        # Callers that omit scope inherit the payload's explicit scope (the
        # bridge draft path, whose payload now always sets scope explicitly).
        effective_scope = "code" if derived_scope == "code" else (requested_scope or derived_scope)
        criteria: tuple[str, ...] = ()
        contract_digest = ""
        if payload.authorize_code:
            if caller_contract:
                raise PilotError("invalid_request")
            # An explicit docs scope contradicts code authorization; an
            # omitted scope is upgraded to code by the authorization itself.
            if requested_scope == "docs" or (
                requested_scope is None and derived_scope != "code" and not payload.test_paths
            ):
                raise PilotError("invalid_request")
            if (
                not approving_owner
                or not payload.acceptance
                or not payload.test_paths
                or not all(item.strip() for item in (*payload.acceptance, *payload.test_paths))
            ):
                raise PilotError("invalid_request")
            effective_scope = "code"
            criteria = tuple(f"acceptance-{index}" for index, _ in enumerate(payload.acceptance, 1))
            contract_digest = _contract_digest(self._repo, approving_owner, criteria, payload)
        elif caller_contract:
            # A caller-supplied contract is never trusted verbatim: recompute
            # the expected digest server-side (same computation as the
            # authorize_code branch) from server-held repo/owner values and
            # the derived criteria, and compare in constant time. Missing
            # authorize inputs reject, forcing the authorize_code path.
            if requested_scope == "docs":
                raise PilotError("invalid_request")
            if (
                not approving_owner
                or not payload.acceptance
                or not payload.test_paths
                or not all(item.strip() for item in (*payload.acceptance, *payload.test_paths))
            ):
                raise PilotError("invalid_request")
            effective_scope = "code"
            criteria = tuple(f"acceptance-{index}" for index, _ in enumerate(payload.acceptance, 1))
            expected_digest = _contract_digest(self._repo, approving_owner, criteria, payload)
            if not hmac.compare_digest(caller_contract.lower(), expected_digest):
                raise PilotError("invalid_request")
            contract_digest = expected_digest
        with self._lock:
            try:
                job, replayed = self._ops.submit_once(
                    request_key=request_id,
                    fingerprint=fingerprint,
                    title=payload.title,
                    task=payload.task,
                    repo=self._repo,
                    acceptance=payload.acceptance,
                    test_paths=payload.test_paths,
                    language=payload.language,
                    scope=effective_scope,
                    acceptance_ids=criteria or caller_ids,
                    contract_sha256=contract_digest,
                )
            except ValueError:
                raise PilotError("conflict") from None
            return _safe_job(job), replayed

    def _observe_claims(self, ops: Any) -> None:
        """Observe the committed CAS claim without changing the lease or fence.

        Blacksmith's claim method is wrapped on this gateway's own ops instance:
        its return is the job that this dispatch actually claimed. The receipt
        is published at commit time; the worker's verdict replaces it later.
        """
        original: Callable[[ForgeJob], ForgeJob | None] = ops._claim_job

        def observed(candidate: ForgeJob) -> ForgeJob | None:
            claimed = original(candidate)
            if claimed is not None:
                with self._dispatch_lock:
                    self._last = {
                        "ok": True,
                        "job_id": claimed.job_id,
                        "state": claimed.state.value,
                        "error": None,
                    }
            return claimed

        ops._claim_job = observed

    def dispatch(self) -> None:
        with self._dispatch_lock:
            if self._dispatch_running:
                raise PilotError("conflict")
            self._dispatch_running = True
            self._last = None
            thread = threading.Thread(target=self._run_dispatch, daemon=True)
            self._dispatch_thread = thread
        thread.start()

    def dispatch_status(self) -> dict[str, Any]:
        with self._dispatch_lock:
            last = None if self._last is None else dict(self._last)
            return {"running": self._dispatch_running, "last": last}

    def _run_dispatch(self) -> None:
        outcome: dict[str, Any] = {
            "ok": False,
            "job_id": None,
            "state": None,
            "error": None,
        }
        box: dict[str, Any] = {}
        done = threading.Event()

        def worker() -> None:
            box["error"] = "DispatchFailed"
            try:
                box["job"] = self._ops.dispatch_next()
            except _DISPATCH_EXCEPTIONS as exc:
                box["error"] = _safe_error(exc)
            else:
                box["error"] = None
            finally:
                done.set()

        runner = threading.Thread(target=worker, daemon=True)
        runner.start()
        if not done.wait(_DISPATCH_TIMEOUT_S):
            outcome["error"] = "DispatchTimeout"
            outcome["state"] = "uncertain"
            with self._dispatch_lock:
                self._last = outcome
            reaper = threading.Thread(target=self._reap_dispatch, args=(runner,), daemon=True)
            self._reaper_thread = reaper
            reaper.start()
            return
        error = box.get("error")
        if error is not None:
            outcome["error"] = error
        else:
            job = box.get("job")
            outcome["ok"] = True
            if isinstance(job, ForgeJob):
                outcome["job_id"] = job.job_id
                outcome["state"] = job.state.value
        with self._dispatch_lock:
            self._last = outcome
            self._dispatch_running = False

    def _reap_dispatch(self, worker: threading.Thread) -> None:
        """Keep the attempt active until the inner worker really ends."""
        worker.join()
        with self._dispatch_lock:
            self._dispatch_running = False

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._ops.close()
            self._reports.close()
            if self._map_store is not None:
                self._map_store.close()

    def shutdown(self) -> None:
        with self._dispatch_lock:
            thread = self._dispatch_thread
            reaper = getattr(self, "_reaper_thread", None)
        if thread is not None and thread.is_alive():
            thread.join(timeout=_SHUTDOWN_JOIN_S)
        if reaper is not None and reaper.is_alive():
            reaper.join(timeout=_SHUTDOWN_JOIN_S)
        self.close()


_GATEWAY_LOCK = threading.RLock()


def _gateway(request: Request) -> ForgeGateway:
    db = getattr(request.app.state, "forge_db", None)
    repo = getattr(request.app.state, "forge_repo", None)
    if (
        not isinstance(db, Path)
        or not db.is_absolute()
        or not isinstance(repo, Path)
        or not repo.is_absolute()
        or not repo.is_dir()
    ):
        raise PilotError("disabled")
    with _GATEWAY_LOCK:
        gateway = getattr(request.app.state, "forge_gateway", None)
        if not isinstance(gateway, ForgeGateway):
            gateway = ForgeGateway(db, repo)
            request.app.state.forge_gateway = gateway
        return gateway


def _call(request: Request, operation: Callable[[ForgeGateway], _T]) -> _T:
    try:
        return operation(_gateway(request))
    except PilotError:
        raise
    except KeyError:
        raise PilotError("not_found") from None
    except Exception:  # noqa: BLE001
        raise PilotError("disabled") from None


def close_forge(application: FastAPI) -> None:
    with _GATEWAY_LOCK:
        gateway = getattr(application.state, "forge_gateway", None)
        if isinstance(gateway, ForgeGateway):
            try:
                gateway.shutdown()
            except Exception:  # noqa: BLE001
                application.state.forge_gateway = None


@router.get("/status")
async def forge_status(request: Request) -> JSONResponse:
    await _boundary(request)
    status = _call(request, lambda gateway: gateway.status())
    return JSONResponse(content={"status": status, "caveats": list(_CAVEATS)})


@router.get("/metrics")
async def forge_metrics(request: Request) -> JSONResponse:
    await _boundary(request)
    metrics = _call(request, lambda gateway: gateway.metrics())
    return JSONResponse(content={"metrics": metrics, "caveats": list(_CAVEATS)})


@router.get("/jobs/{job_id}")
async def forge_job(request: Request, job_id: str) -> JSONResponse:
    await _boundary(request)
    if not job_id or len(job_id) > 128:
        raise PilotError("not_found")
    job = _call(request, lambda gateway: gateway.get(job_id))
    return JSONResponse(content={"job": job})


@router.post("/jobs")
async def submit_job(request: Request) -> JSONResponse:
    _pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = ForgeJobRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    fingerprint = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    job, replayed = _call(
        request,
        lambda gateway: gateway.submit(
            request_id=payload.request_id,
            fingerprint=fingerprint,
            payload=payload,
            scope=payload.scope,
            approving_owner=principal.owner_id,
        ),
    )
    return JSONResponse(
        status_code=200 if replayed else 202,
        content={"job": job, "replayed": replayed, "caveats": list(_QUEUED_CAVEATS)},
    )


@router.post("/dispatch")
async def dispatch_forge(request: Request) -> JSONResponse:
    _pilot, _principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        DispatchRequest.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    _call(request, lambda gateway: gateway.dispatch())
    return JSONResponse(
        status_code=202,
        content={
            "started": True,
            "replayed": False,
            "caveats": list(_DISPATCH_CAVEATS),
        },
    )


@router.get("/dispatch")
async def forge_dispatch(request: Request) -> JSONResponse:
    await _boundary(request)
    return JSONResponse(content=_call(request, lambda gateway: gateway.dispatch_status()))
