"""Forge submit/receipt atomicity: one job per request key, replay-safe."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agency.admission.models import PilotError
from agency.forge.admission import admit_submission
from agency.forge.candidate import CandidateArtifact
from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport
from agency.prototype import forge_api as forge_api_module
from agency.prototype.forge_api import ForgeGateway, ForgeJobRequest
from agency.tui.forge_app import build_from_spec


@pytest.fixture(autouse=True)
def _striker_on_path(striker_on_path: None) -> None:
    """Every test here fakes the striker or never launches it."""


def test_job_and_request_key_are_committed_together(tmp_path: Path) -> None:
    db = tmp_path / "forge.db"
    ops = BlacksmithOps(str(db))
    try:
        job, replayed = ops.submit_once(
            request_key="weather-draft",
            fingerprint="fp-1",
            title="Weather tool",
            task="build a weather tool",
            repo=str(tmp_path),
        )
        assert replayed is False
        assert job.state is JobState.QUEUED

        # Reopening finds both rows: no orphan job from a torn write.
        ops.close()
        ops = BlacksmithOps(str(db))
        again, replayed = ops.submit_once(
            request_key="weather-draft",
            fingerprint="fp-1",
            title="Weather tool",
            task="build a weather tool",
            repo=str(tmp_path),
        )
        assert replayed is True
        assert again.job_id == job.job_id
        with pytest.raises(ValueError):
            ops.submit_once(
                request_key="weather-draft",
                fingerprint="fp-2",
                title="Weather tool",
                task="build a weather tool",
                repo=str(tmp_path),
            )
    finally:
        ops.close()


def test_forge_gateway_replays_without_second_job(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="weather-draft", title="Weather tool", task="build a weather tool"
        )
        first, replayed = gateway.submit(
            request_id="weather-draft", fingerprint="fp-1", payload=payload
        )
        second, replayed_again = gateway.submit(
            request_id="weather-draft", fingerprint="fp-1", payload=payload
        )
        assert replayed is False and replayed_again is True
        assert first["job_id"] == second["job_id"]
        with pytest.raises(PilotError) as conflict:
            gateway.submit(request_id="weather-draft", fingerprint="fp-2", payload=payload)
        assert conflict.value.code == "conflict"
    finally:
        gateway.close()


def test_forge_gateway_derives_code_scope_and_replay_preserves_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="web-app-draft",
            title="Build a web app",
            task="Implement a weather web application",
            acceptance=["tests pass"],
            test_paths=["tests/test_app.py"],
            authorize_code=True,
        )
        first, replayed = gateway.submit(
            request_id="web-app-draft",
            fingerprint="fp-web",
            payload=payload,
            scope="code",
            approving_owner="owner-1",
        )
        assert replayed is False
        assert first["scope"] == "code"
        assert len(first["contract_sha256"]) == 64
        assert first["acceptance_ids"]
        assert first["test_paths"] == ["tests/test_app.py"]
        second, replayed_again = gateway.submit(
            request_id="web-app-draft",
            fingerprint="fp-web",
            payload=payload,
            scope="code",
            approving_owner="owner-1",
        )
        assert replayed_again is True
        assert second == first
        raw = gateway.raw_job(first["job_id"])
        assert raw.scope == "code"
        assert gateway._ops.status().total == 1
    finally:
        gateway.close()


def test_forge_gateway_derives_scope_when_caller_omits_it(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="web-app-derived",
            title="Build a web app",
            task="Implement a weather web application",
            test_paths=["tests/test_app.py"],
        )
        job, _replayed = gateway.submit(
            request_id="web-app-derived", fingerprint="fp-derived", payload=payload
        )
        assert job["scope"] == "code"
        assert job["contract_sha256"] == ""
        blocked = gateway._ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "contract" in blocked.failure_detail
    finally:
        gateway.close()


def test_forge_gateway_wire_docs_scope_cannot_downgrade_derived_code(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="wire-downgrade",
            title="Build a web app",
            task="Implement a weather web application",
            test_paths=["tests/test_app.py"],
            scope="docs",
        )
        job, _ = gateway.submit(
            request_id="wire-downgrade", fingerprint="fp-wire", payload=payload, scope="docs"
        )
        assert job["scope"] == "code"
        assert job["contract_sha256"] == ""
        blocked = gateway._ops.dispatch_next()
        assert blocked is not None and blocked.state is JobState.BLOCKED
        assert "contract" in blocked.failure_detail
    finally:
        gateway.close()


def test_forge_gateway_wire_code_intent_beats_doc_paths_and_doc_text(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        cases = (
            ("wire-docpaths-codeintent", "docs/guide.md", "Write the authentication flow"),
            ("wire-doc-login-endpoint", "README.md", "document the login endpoint"),
        )
        for request_id, test_path, task in cases:
            payload = ForgeJobRequest(
                request_id=request_id,
                title="Docs update",
                task=task,
                test_paths=[test_path],
                scope="docs",
            )
            job, _ = gateway.submit(
                request_id=request_id, fingerprint=f"fp-{request_id}", payload=payload
            )
            assert job["scope"] == "code", request_id
            assert job["contract_sha256"] == ""
            blocked = gateway._ops.dispatch_next()
            assert blocked is not None and blocked.state is JobState.BLOCKED
            assert "contract" in blocked.failure_detail
    finally:
        gateway.close()


def _server_contract_digest(repo: Path, owner: str, payload: ForgeJobRequest) -> str:
    """Mirror the server authorize_code computation over this exact payload."""
    criteria = tuple(f"acceptance-{index}" for index, _ in enumerate(payload.acceptance, 1))
    return hashlib.sha256(
        json.dumps(
            [str(repo), owner, criteria, payload.model_dump(mode="json")],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def test_forge_gateway_rejects_forged_caller_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        for index, forged in enumerate(("00" * 32, "f" * 64)):
            payload = ForgeJobRequest(
                request_id=f"forged-{index}",
                title="Build a web app",
                task="Implement a weather web application",
                acceptance=["tests pass"],
                test_paths=["tests/test_app.py"],
            )
            with pytest.raises(PilotError) as rejected:
                gateway.submit(
                    request_id=f"forged-{index}",
                    fingerprint=f"fp-forged-{index}",
                    payload=payload,
                    scope="code",
                    approving_owner="owner-1",
                    contract_sha256=forged,
                )
            assert rejected.value.code == "invalid_request"
        assert gateway._ops.status().total == 0
    finally:
        gateway.close()


def test_forge_gateway_rejects_caller_contract_without_authorize_inputs(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="contract-no-owner",
            title="Build a web app",
            task="Implement a weather web application",
            acceptance=["tests pass"],
            test_paths=["tests/test_app.py"],
        )
        digest = _server_contract_digest(repo, "owner-1", payload)
        with pytest.raises(PilotError) as rejected:
            gateway.submit(
                request_id="contract-no-owner",
                fingerprint="fp-no-owner",
                payload=payload,
                scope="code",
                contract_sha256=digest,
            )
        assert rejected.value.code == "invalid_request"
        assert gateway._ops.status().total == 0
    finally:
        gateway.close()


def test_forge_gateway_accepts_server_computed_caller_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="verified-contract",
            title="Build a web app",
            task="Implement a weather web application",
            acceptance=["tests pass"],
            test_paths=["tests/test_app.py"],
        )
        digest = _server_contract_digest(repo, "owner-1", payload)
        job, replayed = gateway.submit(
            request_id="verified-contract",
            fingerprint="fp-verified",
            payload=payload,
            scope="code",
            approving_owner="owner-1",
            contract_sha256=digest,
        )
        assert replayed is False
        assert job["scope"] == "code"
        assert job["contract_sha256"] == digest
    finally:
        gateway.close()


def test_forge_gateway_wire_genuine_docs_proceeds_as_docs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="wire-genuine-docs",
            title="Update README",
            task="Fix typo in the documentation",
            test_paths=["README.md"],
            scope="docs",
        )
        job, _ = gateway.submit(
            request_id="wire-genuine-docs", fingerprint="fp-docs", payload=payload, scope="docs"
        )
        assert job["scope"] == "docs"
        assert job["contract_sha256"] == ""
    finally:
        gateway.close()


def _pass_report() -> ExternalAgentReport:
    now = datetime.now(UTC)
    return ExternalAgentReport(
        report_id="synthetic-pass",
        created_at=now,
        worktree_path="synthetic-worktree",
        branch="synthetic-branch",
        command=("opencode", "run"),
        task="synthetic task",
        exit_code=0,
        gate="PASS",
        inspection=InspectionReport(
            report_id="synthetic-inspection", created_at=now, root="synthetic-worktree", gate="PASS"
        ),
        security=SecurityReport(
            report_id="synthetic-security",
            created_at=now,
            root="synthetic-worktree",
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
    )


def test_second_insert_interruption_leaves_no_orphan_and_replay_is_exact(
    tmp_path: Path,
) -> None:
    """A torn insert must not leave a job the retry cannot find by request ID."""
    db = tmp_path / "torn.db"
    ops = BlacksmithOps(str(db))
    observer = sqlite3.connect(str(db))
    try:
        # Fail only the receipt INSERT, after the job INSERT has run in the
        # same transaction. Abort rolls both back: no orphan can survive.
        observer.execute(
            "CREATE TRIGGER fail_receipt BEFORE INSERT ON forge_request_keys"
            " BEGIN SELECT RAISE(ABORT, 'simulated interruption'); END"
        )
        observer.commit()
        with pytest.raises(sqlite3.IntegrityError):
            ops.submit_once(
                request_key="weather-torn",
                fingerprint="fp-1",
                title="Weather tool",
                task="build a weather tool",
                repo=str(tmp_path),
            )
        assert observer.execute("SELECT COUNT(*) FROM forge_jobs").fetchone()[0] == 0
        assert observer.execute("SELECT COUNT(*) FROM forge_request_keys").fetchone()[0] == 0
        observer.execute("DROP TRIGGER fail_receipt")
        observer.commit()
    finally:
        observer.close()
        ops.close()

    reopened = BlacksmithOps(str(db))
    observer = sqlite3.connect(str(db))
    try:
        job, replayed = reopened.submit_once(
            request_key="weather-torn",
            fingerprint="fp-1",
            title="Weather tool",
            task="build a weather tool",
            repo=str(tmp_path),
        )
        assert replayed is False
        assert observer.execute("SELECT COUNT(*) FROM forge_jobs").fetchone()[0] == 1
        assert observer.execute("SELECT COUNT(*) FROM forge_request_keys").fetchone()[0] == 1
        again, replayed_again = reopened.submit_once(
            request_key="weather-torn",
            fingerprint="fp-1",
            title="Weather tool",
            task="build a weather tool",
            repo=str(tmp_path),
        )
        assert replayed_again is True and again.job_id == job.job_id
        assert observer.execute("SELECT COUNT(*) FROM forge_jobs").fetchone()[0] == 1
        assert observer.execute("SELECT COUNT(*) FROM forge_request_keys").fetchone()[0] == 1
    finally:
        observer.close()
        reopened.close()


def test_dispatch_timeout_keeps_running_flag_until_inner_worker_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reply/submit timeout must not clear the active-attempt flag early."""
    entered = threading.Event()
    release = threading.Event()

    def blocking_runner(*_args: Any, **_kwargs: Any) -> ExternalAgentReport:
        entered.set()
        assert release.wait(timeout=10), "inner worker was never released"
        raise RuntimeError("released after the timeout window")

    # Patch the home module before ForgeGateway constructs BlacksmithOps,
    # which local-imports run_external_agent from there.
    monkeypatch.setattr("agency.forge.external_agent.run_external_agent", blocking_runner)
    monkeypatch.setattr(forge_api_module, "_DISPATCH_TIMEOUT_S", 0.05)
    gateway = ForgeGateway(tmp_path / "reaper.db", tmp_path)
    try:
        gateway.submit(
            request_id="reaper-1",
            fingerprint="fp-1",
            payload=ForgeJobRequest(request_id="reaper-1", title="Reaper", task="blocked work"),
        )
        gateway.dispatch()
        assert entered.wait(timeout=5), "inner worker never entered"
        last: dict[str, Any] = {}
        running = False
        for _ in range(300):
            status = gateway.dispatch_status()
            if status["last"] is not None and status["last"].get("error") == "DispatchTimeout":
                last = status["last"]
                running = status["running"]
                break
            time.sleep(0.01)
        assert last, "dispatch timeout outcome was never recorded"
        assert last["state"] == "uncertain"
        assert running is True, "running flag cleared while inner worker is active"
        release.set()
        for _ in range(300):
            if not gateway.dispatch_status()["running"]:
                break
            time.sleep(0.01)
        assert gateway.dispatch_status()["running"] is False
    finally:
        release.set()
        gateway.shutdown()


def test_claim_is_compare_and_swapped_and_verdict_is_attempt_fenced(
    tmp_path: Path,
) -> None:
    """A stale snapshot cannot claim, beat, or verdict a newer attempt."""
    db = tmp_path / "fence.db"
    entered = threading.Event()
    release = threading.Event()

    def blocking_runner(*_args: Any, **_kwargs: Any) -> ExternalAgentReport:
        entered.set()
        assert release.wait(timeout=10), "runner was never released"
        return _pass_report()

    ops = BlacksmithOps(str(db), runner=blocking_runner)
    other = BlacksmithOps(str(db), runner=blocking_runner)
    worker: threading.Thread | None = None
    try:
        job = ops.submit("Weather tool", "build a weather tool", str(tmp_path), scope="docs")
        stale = other.get(job.job_id)  # snapshot taken before the claim
        done: dict[str, Any] = {}

        def dispatch() -> None:
            done["job"] = ops.dispatch_next()

        worker = threading.Thread(target=dispatch, daemon=True)
        worker.start()
        assert entered.wait(timeout=5), "claiming worker never entered"
        claimed = other.get(job.job_id)
        assert claimed.state is JobState.DISPATCHED and claimed.attempts == 1
        assert claimed.lease_owner == ops._worker_id
        assert ops._claim_job(stale) is None, "stale snapshot re-claimed a live attempt"
        assert other.dispatch_next() is None, "a second worker selected a claimed job"
        assert other.heartbeat(job.job_id, owner="someone-else", attempt=1) is None, (
            "a foreign owner refreshed the lease"
        )
        assert other.heartbeat(job.job_id, owner=ops._worker_id, attempt=2) is None, (
            "a stale attempt refreshed the lease"
        )
        fenced = other.record_verdict(job.job_id, _pass_report(), attempt=2, owner=ops._worker_id)
        assert fenced is None, "a stale attempt never writes a verdict"
        untouched = other.get(job.job_id)
        assert untouched.state is JobState.DISPATCHED and untouched.attempts == 1

        release.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
        final = other.get(job.job_id)
        assert final.state is JobState.AWAITING_HUMAN
        assert final.merge_report_id
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=5)
        other.close()
        ops.close()


# --------------------------------------------------------------------------- #
# B06: one admitted task crosses the queue boundary exactly once
# --------------------------------------------------------------------------- #
def test_admitted_task_crosses_the_queue_boundary_exactly_once(tmp_path: Path) -> None:
    """admission -> submit_once -> one durable job -> one claim/attempt -> status."""
    repo = str(tmp_path)
    payload = ForgeJobRequest(
        request_id="req-integrated",
        title="Document the sorter",
        task="write docs for the sorter",
        scope="docs",
    )
    admission = admit_submission(repo=repo, payload=payload, scope="docs")
    assert admission.effective_scope == "docs"

    calls: list[tuple[Any, ...]] = []

    def runner(*args: Any, **_kwargs: Any) -> ExternalAgentReport:
        calls.append(args)
        return _pass_report()

    ops = BlacksmithOps(
        str(tmp_path / "queue.db"), runner=runner, evidence=EvidenceStore(":memory:")
    )
    try:
        submitted: dict[str, Any] = {
            "request_key": payload.request_id,
            "fingerprint": "fp-integrated",
            "title": payload.title,
            "task": payload.task,
            "repo": repo,
            "scope": admission.effective_scope,
            "acceptance_ids": admission.acceptance_ids,
            "contract_sha256": admission.contract_digest,
        }
        job, replayed = ops.submit_once(**submitted)
        assert replayed is False
        assert ops.status().total == 1
        assert ops.status().by_state == {"QUEUED": 1}

        done = ops.dispatch_next()
        assert done is not None
        assert done.job_id == job.job_id
        assert done.attempts == 1
        assert done.state is JobState.AWAITING_HUMAN
        assert done.gate == "PASS"
        assert done.report_id == "synthetic-pass"
        assert len(calls) == 1, "one dispatch must mean exactly one worker call"
        assert ops.dispatch_next() is None, "nothing is left to claim"
        assert ops.get(job.job_id).attempts == 1

        again, replayed_again = ops.submit_once(**submitted)
        assert replayed_again is True
        assert again.job_id == job.job_id
        assert ops.status().total == 1
        assert ops.get(job.job_id).attempts == 1
        assert len(calls) == 1
    finally:
        ops.close()


def test_direct_build_is_not_a_queued_job(tmp_path: Path) -> None:
    """build_from_spec produces a result, never a Blacksmith job row."""
    ops = BlacksmithOps(str(tmp_path / "queue.db"), evidence=EvidenceStore(":memory:"))
    try:
        assert ops.status().total == 0
        result = build_from_spec(
            tmp_path,
            "build a sorter\nscope: stdin\nacceptance: sorted\ntest_plan: pytest\nrepo: .\n",
            agent_runner=lambda *_a, **_k: _pass_report(),
            pipeline_runner=lambda *_a, **_k: SimpleNamespace(
                gate="PASS",
                inspection=SimpleNamespace(gate="PASS"),
                security=SimpleNamespace(gate="PASS"),
                tests=None,
            ),
            worktree_remover=lambda *_: None,
            candidate_exporter=lambda _wt, out: CandidateArtifact(
                artifact_id="candidate-direct",
                base_commit="0" * 40,
                format="git-patch",
                sha256=hashlib.sha256(b"x").hexdigest(),
                payload_path=str(out),
                size_bytes=1,
            ),
        )
        assert result.gate == "PASS"
        assert ops.status().total == 0, "a direct build never touches the queue"
        assert ops.dispatch_next() is None
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# Distributed workers: two organizations share one Forge ledger
# --------------------------------------------------------------------------- #
def test_worker_from_another_organization_cannot_claim_a_leased_job(
    tmp_path: Path,
) -> None:
    """A live lease is exclusive: org B cannot claim, renew or verdict org A's job."""
    entered = threading.Event()
    release = threading.Event()

    def blocking_runner(*_args: Any, **_kwargs: Any) -> ExternalAgentReport:
        entered.set()
        assert release.wait(timeout=10), "org A's worker was never released"
        return _pass_report()

    db = tmp_path / "shared.db"
    org_a = BlacksmithOps(str(db), runner=blocking_runner)
    org_b = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
    worker: threading.Thread | None = None
    try:
        job_a = org_a.submit("Org A job", "build A", str(tmp_path), scope="docs")
        job_b = org_b.submit("Org B job", "build B", str(tmp_path), scope="docs")
        stale = org_b.get(job_a.job_id)  # pre-claim snapshot of org A's job

        def dispatch_a() -> None:
            org_a.dispatch_next()

        worker = threading.Thread(target=dispatch_a, daemon=True)
        worker.start()
        assert entered.wait(timeout=5), "org A's worker never claimed"
        leased = org_b.get(job_a.job_id)
        assert leased.state is JobState.DISPATCHED
        assert leased.lease_owner == org_a._worker_id
        assert leased.attempts == stale.attempts + 1

        # Even holding the current lease facts, org B can neither claim the
        # job, renew its lease, nor record a verdict over it.
        assert org_b._claim_job(stale) is None
        assert (
            org_b.heartbeat(
                job_a.job_id,
                owner=org_b._worker_id,
                lease_gen=leased.lease_gen,
                attempt=leased.attempts,
            )
            is None
        )
        assert (
            org_b.record_verdict(
                job_a.job_id,
                _pass_report(),
                lease_gen=leased.lease_gen,
                attempt=leased.attempts,
                owner=org_b._worker_id,
            )
            is None
        )
        untouched = org_b.get(job_a.job_id)
        assert untouched.state is JobState.DISPATCHED
        assert untouched.report_id == "" and untouched.artifact_sha256 == ""

        # Org B's worker claims org B's own job, never org A's.
        done_b = org_b.dispatch_next()
        assert done_b is not None and done_b.job_id == job_b.job_id

        release.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
        final_a = org_a.get(job_a.job_id)
        assert final_a.state is JobState.AWAITING_HUMAN
        assert final_a.report_id == "synthetic-pass"
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=5)
        org_b.close()
        org_a.close()


def test_stale_worker_verdict_from_another_organization_cannot_overwrite(
    tmp_path: Path,
) -> None:
    """Org B's stale or foreign verdict never rewrites org A's leased job."""
    entered = threading.Event()
    release = threading.Event()

    def blocking_runner(*_args: Any, **_kwargs: Any) -> ExternalAgentReport:
        entered.set()
        assert release.wait(timeout=10), "org A's worker was never released"
        return _pass_report()

    db = tmp_path / "shared.db"
    org_a = BlacksmithOps(str(db), runner=blocking_runner)
    org_b = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
    worker: threading.Thread | None = None
    try:
        job = org_a.submit("Org A job", "build A", str(tmp_path), scope="docs")
        stale = org_b.get(job.job_id)  # attempt 0, generation 0
        worker = threading.Thread(target=org_a.dispatch_next, daemon=True)
        worker.start()
        assert entered.wait(timeout=5), "org A's worker never claimed"
        live = org_b.get(job.job_id)

        foreign_attempts = {
            # A snapshot taken before the claim: a superseded lease.
            "stale": (stale.lease_gen, stale.attempts, ""),
            # The current lease numbers, but presented by another worker.
            "foreign": (live.lease_gen, live.attempts, org_b._worker_id),
        }
        for label, (lease_gen, attempt, owner) in foreign_attempts.items():
            assert (
                org_b.record_verdict(
                    job.job_id,
                    _pass_report(),
                    lease_gen=lease_gen,
                    attempt=attempt,
                    owner=owner,
                )
                is None
            ), label
        untouched = org_b.get(job.job_id)
        assert untouched.state is JobState.DISPATCHED
        assert untouched.report_id == "" and untouched.artifact_sha256 == ""
        fenced = org_b._conn.execute(
            "SELECT COUNT(*) FROM forge_job_events WHERE job_id = ? AND event = 'result_fenced'",
            (job.job_id,),
        ).fetchone()[0]
        assert fenced >= 1

        release.set()
        worker.join(timeout=5)
        final = org_a.get(job.job_id)
        assert final.state is JobState.AWAITING_HUMAN
        assert final.report_id == "synthetic-pass"
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=5)
        org_b.close()
        org_a.close()


def test_expired_lease_of_one_organization_is_recovered_without_duplicate_execution(
    tmp_path: Path,
) -> None:
    """Org A's lost worker becomes uncertain; org B neither runs nor revives it."""
    db = tmp_path / "shared.db"
    org_a = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
    job = org_a.submit("Org A job", "build A", str(tmp_path), scope="docs")
    claimed = org_a._claim_job(job)
    assert claimed is not None
    # The worker died long ago: its last heartbeat is far outside the TTL.
    backdated = claimed.model_copy(update={"heartbeat_at": "2020-01-01T00:00:00+00:00"})
    org_a._conn.execute(
        "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
        (backdated.model_dump_json(), job.job_id),
    )
    org_a._conn.commit()
    org_a.close()  # the worker is gone

    org_b = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
    try:
        recovered = org_b.get(job.job_id)
        assert recovered.state is JobState.UNCERTAIN
        events = org_b._conn.execute(
            "SELECT event FROM forge_job_events WHERE job_id = ? ORDER BY seq",
            (job.job_id,),
        ).fetchall()
        assert "job_uncertain" in [row[0] for row in events]

        own = org_b.submit("Org B job", "build B", str(tmp_path), scope="docs")
        done = org_b.dispatch_next()
        assert done is not None and done.job_id == own.job_id
        # The dead organization's job is never auto-resumed or re-executed.
        assert org_b.get(job.job_id).state is JobState.UNCERTAIN
        assert org_b.status().total == 2
    finally:
        org_b.close()


def test_late_verdict_after_lease_recovery_is_fenced(tmp_path: Path) -> None:
    """A worker that outlived its lease never overwrites the recovered row."""
    db = tmp_path / "late.db"
    ops = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
    try:
        job = ops.submit("Late worker", "build", str(tmp_path), scope="docs")
        claimed = ops._claim_job(job)
        assert claimed is not None and claimed.state is JobState.DISPATCHED
        # The worker stalls past its lease: its last heartbeat is far outside
        # the TTL, so another process reaps the job on reopen.
        backdated = claimed.model_copy(update={"heartbeat_at": "2020-01-01T00:00:00+00:00"})
        ops._conn.execute(
            "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
            (backdated.model_dump_json(), job.job_id),
        )
        ops._conn.commit()
        reaper = BlacksmithOps(str(db), runner=lambda *_a, **_k: _pass_report())
        try:
            recovered = reaper.get(job.job_id)
            assert recovered.state is JobState.UNCERTAIN
            # Recovery retires the old lease generation: the dead worker's
            # tokens can never match the row again.
            assert recovered.lease_gen == claimed.lease_gen + 1
        finally:
            reaper.close()

        # The worker wakes with the tokens it held: the verdict is refused.
        assert (
            ops.record_verdict(
                job.job_id,
                _pass_report(),
                lease_gen=claimed.lease_gen,
                attempt=claimed.attempts,
                owner=claimed.lease_owner,
            )
            is None
        )
        # A legacy verdict that omits the tokens is refused by the state guard.
        assert ops.record_verdict(job.job_id, _pass_report()) is None
        assert ops.get(job.job_id).state is JobState.UNCERTAIN
        # The worker's own failure path is compare-and-set fenced as well.
        assert ops._transition(claimed, JobState.FAILED, "job_failed", "late crash") is None
        assert ops.get(job.job_id).state is JobState.UNCERTAIN

        # The owning worker's verdict on a live lease still lands.
        own = ops.submit("Owning worker", "build", str(tmp_path), scope="docs")
        done = ops.dispatch_next()
        assert done is not None and done.job_id == own.job_id
        assert done.state is JobState.AWAITING_HUMAN
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# X12: feature-bound qualification cannot be bypassed by omission
# --------------------------------------------------------------------------- #
def test_managed_submission_without_feature_identity_is_refused(tmp_path: Path) -> None:
    from agency.forge.evidence import EvidenceStore

    ops = BlacksmithOps(
        str(tmp_path / "queue.db"),
        runner=lambda *_a, **_k: _pass_report(),
        evidence=EvidenceStore(":memory:"),
    )
    try:
        # A managed (spec-required) request with no feature identity is
        # refused instead of silently skipping the spec gate.
        with pytest.raises(ValueError, match="feature"):
            ops.submit_once(
                request_key="managed-1",
                fingerprint="fp-managed",
                title="managed",
                task="do managed work",
                repo=str(tmp_path),
                spec_required=True,
            )

        job, replayed = ops.submit_once(
            request_key="managed-2",
            fingerprint="fp-managed",
            title="managed",
            task="do managed work",
            repo=str(tmp_path),
            feature="checkout",
            spec_required=True,
        )
        assert replayed is False
        assert job.feature == "checkout"
        assert job.spec_required is True

        # Identity is bound, but no spec files exist: dispatch blocks at the
        # spec gate rather than running the worker unqualified.
        blocked = ops.dispatch_next()
        assert blocked is not None
        assert blocked.job_id == job.job_id
        assert blocked.state is JobState.BLOCKED
        assert "spec" in (blocked.failure_detail or "").lower()
        assert blocked.report_id == ""  # no report was produced
        assert blocked.job_id != "managed-2"  # job id is its own identity
    finally:
        ops.close()
