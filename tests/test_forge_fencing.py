"""Hermetic tests for Forge lease fencing and authorized acceptance (gaps 396/397)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from agency.forge.evidence import EvidenceStore
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, ForgeJob, JobState, derive_intake_scope
from agency.forge.promotion_ledger import PromotionLedger
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report

CONTRACT = "c" * 64


def _promoted(tmp_path: Path) -> PromotionLedger:
    """Apprentice ledger promoted to A2 (standard/code requires A2)."""
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    ledger.record_promotion("apprentice-1", approver="human-lead", rung="A2")
    return ledger


def _ops(tmp_path: Path, runner, **over) -> BlacksmithOps:
    return BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        **over,
    )


def _write_spec(repo: Path, feature: str, holdout_body: str) -> None:
    spec = repo / "specs" / feature
    spec.mkdir(parents=True, exist_ok=True)
    for name in ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md"):
        (spec / name).write_text(f"# {name}\n", encoding="utf-8")
    holdout = repo / ".factory" / "holdout"
    holdout.mkdir(parents=True, exist_ok=True)
    (holdout / f"test_{feature}_hidden.py").write_text(holdout_body, encoding="utf-8")


# --------------------------------------------------------------------------- #
# gap 396: atomic claim + generation fencing
# --------------------------------------------------------------------------- #
def test_two_ops_contend_exactly_one_claim(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    def runner(*_a, **_k):
        calls.append(1)
        started.set()
        assert release.wait(10), "worker was never released"
        return _report()

    ops_instances = [_ops(tmp_path, runner) for _ in range(4)]
    try:
        job = ops_instances[0].submit("t", "task", FAKE_REPO)
        results: list[object] = []
        gate = threading.Barrier(len(ops_instances))

        def work(ops: BlacksmithOps) -> None:
            gate.wait(timeout=10)
            results.append(ops.dispatch_next())

        threads = [threading.Thread(target=work, args=(o,)) for o in ops_instances]
        for thread in threads:
            thread.start()
        assert started.wait(10)
        release.set()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()
        assert len([r for r in results if r is not None]) == 1
        assert len(calls) == 1
        stored = ops_instances[0].get(job.job_id)
        assert stored.attempts == 1
        assert stored.lease_gen == 1
        assert stored.state is JobState.AWAITING_HUMAN
        count = (
            ops_instances[0]
            ._conn.execute(
                "SELECT COUNT(*) FROM forge_job_events WHERE job_id = ? AND event = ?",
                (job.job_id, "job_dispatched"),
            )
            .fetchone()[0]
        )
        assert count == 1
    finally:
        for ops in ops_instances:
            ops.close()


def test_stale_verdict_after_expired_lease_redispatch_is_fenced(tmp_path: Path) -> None:
    reports = [_report(), _report()]

    def runner(*_a, **_k):
        return reports.pop(0)

    ops_events: list[tuple[str, dict]] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "e.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "m.db")),
        audit_sink=lambda event, payload: ops_events.append((event, payload)),
    )
    try:
        job = ops.submit("t", "task", FAKE_REPO)
        first = ops.dispatch_next()
        assert first is not None and first.state is JobState.AWAITING_HUMAN
        requeued = first.model_copy(update={"state": JobState.QUEUED, "heartbeat_at": ""})
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ?, document = ? WHERE job_id = ?",
            (JobState.QUEUED.value, requeued.model_dump_json(), job.job_id),
        )
        ops._conn.commit()
        second = ops.dispatch_next()
        assert second is not None and second.lease_gen == first.lease_gen + 1
        before = ops.get(job.job_id)
        fenced = ops.record_verdict(job.job_id, _report(), lease_gen=first.lease_gen)
        assert fenced is None
        after = ops.get(job.job_id)
        assert after.report_id == before.report_id
        assert after.state == before.state
        assert any(e == "result_fenced" for e, _ in ops_events)
    finally:
        ops.close()


@pytest.mark.parametrize("role", ["apprentice", "striker"])
def test_stale_attempt_profile_cannot_act_on_successor_attempt(tmp_path: Path, role: str) -> None:
    """One internal Apprentice and one external Striker fixture: a receipt
    from attempt N is refused once attempt N+1 holds the lease."""
    reports = [_report(), _report()]
    events: list[tuple[str, dict]] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: reports.pop(0),
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        audit_sink=lambda event, payload: events.append((event, payload)),
    )
    try:
        job = ops.submit("t", "task", FAKE_REPO, role=role, job_class="trivial", scope="docs")
        first = ops.dispatch_next()
        assert first is not None and first.report_id
        stale_gen, stale_attempt, stale_owner = (
            first.lease_gen,
            first.attempts,
            first.lease_owner,
        )
        stale_receipt = first.report_id
        # Supersede the attempt exactly as an expired lease would.
        requeued = first.model_copy(update={"state": JobState.QUEUED, "heartbeat_at": ""})
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ?, document = ? WHERE job_id = ?",
            (JobState.QUEUED.value, requeued.model_dump_json(), job.job_id),
        )
        ops._conn.commit()
        successor = ops.dispatch_next()
        assert successor is not None
        assert successor.lease_gen == stale_gen + 1
        assert successor.attempts == stale_attempt + 1
        assert successor.report_id != stale_receipt

        stale_report = _report()
        fenced = ops.record_verdict(
            job.job_id,
            stale_report,
            lease_gen=stale_gen,
            attempt=stale_attempt,
            owner=stale_owner,
        )
        assert fenced is None
        after = ops.get(job.job_id)
        assert after.report_id == successor.report_id
        assert after.state is successor.state
        assert after.artifact_sha256 == successor.artifact_sha256
        # The stale attempt published no receipt and no evidence.
        assert ops.evidence.load(stale_report.report_id) is None
        assert any(event == "result_fenced" for event, _ in events)
    finally:
        ops.close()


def test_attempt_fence_refuses_each_mismatched_token_independently(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        successor = done.model_copy(
            update={
                "state": JobState.DISPATCHED,
                "attempts": done.attempts + 1,
                "lease_gen": done.lease_gen + 1,
                "lease_owner": "successor",
            }
        )
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ?, attempts = ?, lease_gen = ?, document = ?"
            " WHERE job_id = ?",
            (
                JobState.DISPATCHED.value,
                successor.attempts,
                successor.lease_gen,
                successor.model_dump_json(),
                job.job_id,
            ),
        )
        ops._conn.commit()
        receipt_before = ops.get(job.job_id).report_id
        stale_cases = (
            # stale generation, fresh attempt
            {"lease_gen": done.lease_gen, "attempt": successor.attempts, "owner": "successor"},
            # fresh generation, stale attempt
            {"lease_gen": successor.lease_gen, "attempt": done.attempts, "owner": "successor"},
            # fresh tokens, wrong owner
            {"lease_gen": successor.lease_gen, "attempt": successor.attempts, "owner": "impostor"},
        )
        for tokens in stale_cases:
            assert ops.record_verdict(job.job_id, _report(), **tokens) is None
        assert ops.get(job.job_id).report_id == receipt_before
        # Positive control: the exact successor tokens are accepted.
        fresh = _report()
        accepted = ops.record_verdict(
            job.job_id,
            fresh,
            lease_gen=successor.lease_gen,
            attempt=successor.attempts,
            owner="successor",
        )
        assert accepted is not None
        assert accepted.report_id == fresh.report_id
    finally:
        ops.close()


def test_replaced_claim_cannot_block_successor(tmp_path: Path) -> None:
    calls: list[int] = []

    def runner(*_a: object, **_k: object) -> object:
        calls.append(1)
        return _report()

    ops = _ops(tmp_path, runner)
    try:
        job = ops.submit("Build", "do work", FAKE_REPO)
        original_claim = ops._claim_job

        def claim_then_replace(candidate: ForgeJob) -> ForgeJob:
            claimed = original_claim(candidate)
            assert claimed is not None
            successor = claimed.model_copy(
                update={
                    "attempts": claimed.attempts + 1,
                    "lease_gen": claimed.lease_gen + 1,
                    "lease_owner": "successor",
                }
            )
            with ops._transaction() as conn:
                conn.execute(
                    "UPDATE forge_jobs SET attempts = ?, lease_gen = ?, document = ?"
                    " WHERE job_id = ?",
                    (
                        successor.attempts,
                        successor.lease_gen,
                        successor.model_dump_json(),
                        job.job_id,
                    ),
                )
            return claimed

        ops._claim_job = claim_then_replace  # type: ignore[method-assign]
        result = ops.dispatch_next()
        stored = ops.get(job.job_id)
        assert stored is not None
        assert stored.state is JobState.DISPATCHED
        assert stored.lease_gen == 2
        assert stored.lease_owner == "successor"
        assert result is None
        assert calls == []
    finally:
        ops.close()


def test_wrong_generation_heartbeat_is_noop(tmp_path: Path) -> None:
    events: list[tuple[str, dict]] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: _report(),
        audit_sink=lambda event, payload: events.append((event, payload)),
    )
    try:
        ops.submit("t", "task", FAKE_REPO)
        done = ops.dispatch_next()
        assert done is not None
        stored = ops.get(done.job_id)
        bumped = stored.model_copy(
            update={"state": JobState.DISPATCHED, "lease_gen": stored.lease_gen + 1}
        )
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ?, lease_gen = ?, document = ? WHERE job_id = ?",
            (
                JobState.DISPATCHED.value,
                bumped.lease_gen,
                bumped.model_dump_json(),
                done.job_id,
            ),
        )
        ops._conn.commit()
        before = ops.get(done.job_id).heartbeat_at
        noop = ops.heartbeat(done.job_id, owner=ops._worker_id, lease_gen=done.lease_gen)
        assert noop is None
        assert ops.get(done.job_id).heartbeat_at == before
        assert any(e == "heartbeat_fenced" for e, _ in events)
    finally:
        ops.close()


def test_legacy_db_lease_gen_migrates(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE forge_jobs (
            job_id TEXT PRIMARY KEY, state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, document TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE forge_job_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
            event TEXT NOT NULL, from_state TEXT NOT NULL, to_state TEXT NOT NULL,
            at TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
        );
        """
    )
    old = {
        "job_id": "legacy-1",
        "title": "legacy",
        "task": "task",
        "repo": str(tmp_path),
        "state": "QUEUED",
        "attempts": 0,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    conn.execute(
        "INSERT INTO forge_jobs (job_id, state, attempts, document, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("legacy-1", "QUEUED", 0, json.dumps(old), old["created_at"], old["updated_at"]),
    )
    conn.commit()
    conn.close()

    ops = BlacksmithOps(str(db), runner=lambda *_a, **_k: _report())
    try:
        cols = {row[1] for row in ops._conn.execute("PRAGMA table_info(forge_jobs)")}
        assert "lease_gen" in cols
        job = ops.get("legacy-1")
        assert job.lease_gen == 0
        assert job.scope == "docs"
        assert job.contract_sha256 == ""
        done = ops.dispatch_next()
        assert done is not None and done.lease_gen == 1
        assert done.state is JobState.AWAITING_HUMAN
        column = ops._conn.execute(
            "SELECT lease_gen FROM forge_jobs WHERE job_id = ?", ("legacy-1",)
        ).fetchone()[0]
        assert column == 1
    finally:
        ops.close()


def test_legacy_apprentice_job_without_job_class_gets_standard() -> None:
    # Legacy documents predate job_class; blank + apprentice mirrors the
    # submit() resolution ("standard") instead of apprentice_unknown_job_class.
    job = ForgeJob(job_id="legacy-apprentice", title="legacy", role="apprentice")
    assert job.job_class == "standard"
    striker = ForgeJob(job_id="legacy-striker", title="legacy", role="striker")
    assert striker.job_class == ""


def test_explicit_risky_apprentice_job_class_is_preserved_for_refusal() -> None:
    # The validator only fills a BLANK class; an explicit risky apprentice
    # job keeps "risky" so apprentice policy still refuses it at dispatch
    # (see test_forge_apprentice_policy.test_apprentice_refuses_risky_and_unknown_classes).
    job = ForgeJob(job_id="risky-apprentice", title="risky", role="apprentice", job_class="risky")
    assert job.job_class == "risky"


# --------------------------------------------------------------------------- #
# gap 397: authorized acceptance + executed spec holdout
# --------------------------------------------------------------------------- #
def test_code_job_without_contract_blocks_at_dispatch(tmp_path: Path) -> None:
    calls: list[int] = []
    events: list[tuple[str, dict]] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: calls.append(1) or _report(),
        audit_sink=lambda event, payload: events.append((event, payload)),
    )
    try:
        job, replayed = ops.submit_once(
            request_key="software-build",
            fingerprint="software-build-v1",
            title="Build a web app",
            task="Implement the approved work order",
            repo=FAKE_REPO,
            scope="code",
        )
        assert not replayed
        assert job.scope == "code"
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "contract" in done.failure_detail
        assert calls == []
        assert any(e == "contract_gate_blocked" for e, _ in events)
    finally:
        ops.close()


def test_docs_job_and_backlog_docs_dispatch(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        ops.submit("t", "task", FAKE_REPO, scope="docs")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        items = ops.ingest_backlog("## Note A\ndocs body\n", FAKE_REPO, scope="docs")
        assert len(items) == 1 and items[0].scope == "docs"
        ingested = ops.dispatch_next()
        assert ingested is not None and ingested.state is JobState.AWAITING_HUMAN
    finally:
        ops.close()


def test_spec_gate_holdout_actually_runs_at_dispatch(tmp_path: Path) -> None:
    _write_spec(tmp_path, "feat", "raise SystemExit(7)\n")
    events: list[tuple[str, dict]] = []
    calls: list[int] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: calls.append(1) or _report(),
        audit_sink=lambda event, payload: events.append((event, payload)),
    )
    try:
        ops.submit("t", "task", str(tmp_path), feature="feat")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "holdout" in done.failure_detail
        assert calls == []
        assert any(e == "spec_holdout" for e, _ in events)
        assert any(e == "spec_holdout_blocked" for e, _ in events)
    finally:
        ops.close()


def test_submit_derives_code_scope_for_web_app_and_blocks(tmp_path: Path) -> None:
    calls: list[int] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: calls.append(1) or _report(),
        promotion_ledger=_promoted(tmp_path),
        apprentice_identity="apprentice-1",
    )
    try:
        job = ops.submit(
            "Build a web app", "Implement a weather web application with a UI", FAKE_REPO
        )
        assert job.scope == "code"
        assert job.contract_sha256 == ""
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "contract" in done.failure_detail
        assert calls == []
    finally:
        ops.close()


def test_submit_derives_docs_for_docs_work(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job = ops.submit("Update README", "Fix typo in the documentation", str(tmp_path))
        assert job.scope == "docs"
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
    finally:
        ops.close()


def test_submit_once_derives_code_scope_and_replay_preserves_it(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job, replayed = ops.submit_once(
            request_key="web-app-1",
            fingerprint="web-app-v1",
            title="Build a web app",
            task="Implement a weather web application",
            repo=FAKE_REPO,
            test_paths=("tests/test_app.py",),
            acceptance_ids=("ACC-1",),
            contract_sha256=CONTRACT,
        )
        assert replayed is False
        assert job.scope == "code"
        assert job.contract_sha256 == CONTRACT
        assert job.acceptance_ids == ("ACC-1",)
        again, replayed_again = ops.submit_once(
            request_key="web-app-1",
            fingerprint="web-app-v1",
            title="Build a web app",
            task="Implement a weather web application",
            repo=FAKE_REPO,
            test_paths=("tests/test_app.py",),
            acceptance_ids=("ACC-1",),
            contract_sha256=CONTRACT,
        )
        assert replayed_again is True
        assert again.job_id == job.job_id
        assert again.scope == "code"
        assert again.contract_sha256 == CONTRACT
        assert again.acceptance_ids == ("ACC-1",)
    finally:
        ops.close()


def test_submit_explicit_scope_is_honored_and_validated(tmp_path: Path) -> None:
    """Trusted in-process submit honors explicit scope (wire layer differs)."""
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        # In-process BlacksmithOps.submit is the trusted path: an explicit
        # scope from local code is honored even over derived code signals.
        # The wire choke point (prototype.forge_api) must not downgrade --
        # see test_gateway_forge_atomicity wire tests.
        job = ops.submit(
            "Build a web app", "Implement a weather web application", FAKE_REPO, scope="docs"
        )
        assert job.scope == "docs"
        assert (
            derive_intake_scope("Build a web app", "Implement a weather web application") == "code"
        )
        try:
            ops.submit("t", "task", FAKE_REPO, scope="bogus")  # type: ignore[arg-type]
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("bogus scope accepted")
    finally:
        ops.close()


def test_submit_once_rejects_malformed_contract_digest(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        for index, malformed in enumerate(("not-a-digest", "00" * 31, "g" * 64, "a" * 65)):
            try:
                ops.submit_once(
                    request_key=f"malformed-{index}",
                    fingerprint=f"fp-malformed-{index}",
                    title="t",
                    task="task",
                    repo=FAKE_REPO,
                    scope="code",
                    contract_sha256=malformed,
                )
            except ValueError:
                pass
            else:  # pragma: no cover
                raise AssertionError(f"malformed contract accepted: {malformed!r}")
        assert ops.status().total == 0
    finally:
        ops.close()


def test_submit_rejects_malformed_and_oversize_contract(tmp_path: Path) -> None:
    # submit() must align with submit_once: no silent contract truncation.
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        for malformed in ("not-a-digest", "a" * 65, "a" * 129, "A" * 64, "g" * 64):
            try:
                ops.submit(
                    "t",
                    "task",
                    FAKE_REPO,
                    scope="code",
                    contract_sha256=malformed,
                )
            except ValueError:
                pass
            else:  # pragma: no cover
                raise AssertionError(f"submit() accepted contract: {malformed!r}")
        assert ops.status().total == 0
    finally:
        ops.close()


def test_submit_choke_points_reject_overlong_contract_fields(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    overlong_ids = tuple(f"ACC-{index}" for index in range(17))
    long_id = ("x" * 65,)
    many_paths = tuple(f"tests/test_{index}.py" for index in range(17))
    cases = (
        {"acceptance_ids": overlong_ids},
        {"acceptance_ids": long_id},
        {"test_paths": many_paths},
    )
    try:
        for index, fields in enumerate(cases):
            try:
                ops.submit("t", "task", FAKE_REPO, scope="docs", **fields)  # type: ignore[arg-type]
            except ValueError:
                pass
            else:  # pragma: no cover
                raise AssertionError(f"submit() accepted overflow: {sorted(fields)}")
            try:
                ops.submit_once(
                    request_key=f"overflow-{index}",
                    fingerprint=f"fp-overflow-{index}",
                    title="t",
                    task="task",
                    repo=FAKE_REPO,
                    scope="docs",
                    **fields,  # type: ignore[arg-type]
                )
            except ValueError:
                pass
            else:  # pragma: no cover
                raise AssertionError(f"submit_once() accepted overflow: {sorted(fields)}")
        assert ops.status().total == 0
    finally:
        ops.close()


def test_derive_intake_scope_code_signals_beat_doc_signals() -> None:
    # Paraphrased code intent (verb + code noun, no article-noun template).
    assert derive_intake_scope("Auth flow", "Write the authentication flow") == "code"
    assert derive_intake_scope("Importer", "Add CSV export to the importer") == "code"
    # Code intent in text beats all-doc test paths (no doc early-return).
    assert (
        derive_intake_scope(
            "Auth flow",
            "Write the authentication flow",
            test_paths=("docs/guide.md", "README.md"),
        )
        == "code"
    )
    # Doc wording with a code noun is the safe direction: code.
    assert derive_intake_scope("Docs", "document the login endpoint") == "code"
    assert derive_intake_scope("Docs", "update docs for the auth endpoint") == "code"
    # Code filename in text beats doc text.
    assert derive_intake_scope("Docs", "document src/app.py behaviour") == "code"


def test_derive_intake_scope_genuine_docs_stays_docs() -> None:
    assert derive_intake_scope("Update README", "Fix typo in the documentation") == "docs"
    assert (
        derive_intake_scope(
            "Update README", "Fix typo in the documentation", test_paths=("README.md",)
        )
        == "docs"
    )
    assert derive_intake_scope("Changelog", "update the changelog") == "docs"


def test_derive_intake_scope_paraphrase_corpus() -> None:
    # Corpus pinned to ACTUAL derive outcomes (verified against
    # derive_intake_scope). The given paraphrases classify "code" via the
    # risky-route / auth-keyword signals. The "docs" pins below are known
    # misses — FGA-3 residual (LOW): sign-in/session/password paraphrases
    # without an auth*/login/endpoint keyword still derive "docs". This
    # test pins current behavior only; derivation logic is not changed in
    # this lane. When a miss is fixed, flip its pin to "code".
    assert derive_intake_scope("OAuth sign-in", "author an OAuth sign-in sequence") == "code"
    assert derive_intake_scope("", "create the OAuth sign-in sequence") == "code"
    assert derive_intake_scope("", "write the OAuth sign-in sequence") == "code"
    assert derive_intake_scope("", "implement OAuth authentication") == "code"
    assert derive_intake_scope("", "develop a token endpoint") == "code"
    assert derive_intake_scope("", "login flow") == "code"
    # Known-miss paraphrases (FGA-3 residual, LOW) — current outcome: docs.
    assert derive_intake_scope("", "build a sign-in form") == "docs"
    assert derive_intake_scope("", "add sign-in sequence") == "docs"
    assert derive_intake_scope("", "implement session handling") == "docs"
    assert derive_intake_scope("", "add password reset") == "docs"
    assert derive_intake_scope("", "develop user sign-in") == "docs"
    assert derive_intake_scope("", "sign-in flow for users") == "docs"


def test_contract_digest_is_bound_to_work_order_and_evidence(tmp_path: Path) -> None:
    orders: list[str] = []
    report = _report()

    def runner(*_a, **_k):
        orders.append(_a[2])
        return report

    ops = _ops(
        tmp_path,
        runner,
        promotion_ledger=_promoted(tmp_path),
        apprentice_identity="apprentice-1",
    )
    try:
        ops.submit(
            "t",
            "task",
            FAKE_REPO,
            scope="code",
            contract_sha256=CONTRACT,
            acceptance_ids=("ACC-1",),
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert CONTRACT in orders[0]
        assert "ACC-1" in orders[0]
        plain = hashlib.sha256(report.model_dump_json().encode("utf-8")).hexdigest()
        assert done.artifact_sha256 != plain
        evidence = ops.evidence.load(done.report_id)
        assert evidence is not None
        assert evidence.contract_sha256 == CONTRACT
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# D06: recover without double execution
# --------------------------------------------------------------------------- #
_STALE_HEARTBEAT = "2000-01-01T00:00:00+00:00"


def _die_with_stale_lease(ops: BlacksmithOps, job_id: str):  # type: ignore[no-untyped-def]
    """Claim one job, then simulate process death with a stale lease."""
    claimed = ops._claim_job(ops.get(job_id))
    assert claimed is not None and claimed.state is JobState.DISPATCHED
    stale = claimed.model_copy(update={"heartbeat_at": _STALE_HEARTBEAT})
    ops._conn.execute(
        "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
        (stale.model_dump_json(), job_id),
    )
    ops._conn.commit()
    return stale


def test_death_before_claim_leaves_one_claimable_job(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job = ops.submit("t", "task", FAKE_REPO, scope="docs")
    finally:
        ops.close()

    restarted = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        assert restarted.get(job.job_id).state is JobState.QUEUED
        first = restarted.dispatch_next()
        assert first is not None and first.job_id == job.job_id
        assert first.attempts == 1
        assert restarted.dispatch_next() is None, "the job must be claimed exactly once"
    finally:
        restarted.close()


def test_death_after_claim_requires_investigation_and_fences_late_verdict(
    tmp_path: Path,
) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job = ops.submit("t", "task", FAKE_REPO, scope="docs")
        dead = _die_with_stale_lease(ops, job.job_id)
    finally:
        ops.close()

    restarted = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        recovered = restarted.get(job.job_id)
        assert recovered.state is JobState.UNCERTAIN
        assert recovered.lease_gen == dead.lease_gen + 1  # retire_lease, one mechanism
        assert recovered.attempts == dead.attempts
        assert "needs_investigation" in recovered.recovery
        assert restarted.dispatch_next() is None, "an unknown effect is never auto-resumed"

        late = restarted.record_verdict(
            job.job_id,
            _report(),
            lease_gen=dead.lease_gen,
            attempt=dead.attempts,
            owner=dead.lease_owner,
        )

        assert late is None
        final = restarted.get(job.job_id)
        assert final.state is JobState.UNCERTAIN
        assert final.attempts == dead.attempts
        assert final.report_id == "", "the late verdict wrote nothing"
    finally:
        restarted.close()


def test_death_after_artifact_reconciles_by_attempt_and_keeps_it(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        job = ops.submit("t", "task", FAKE_REPO, scope="docs")
        claimed = ops._claim_job(ops.get(job.job_id))
        assert claimed is not None
        # The worker produced an artifact, then died before the verdict.
        ops.checkpoints.record(
            job_id=job.job_id,
            contract_sha256=CONTRACT,
            step_key="src/x.py",
            content="x = 1\n",
            attempt_no=claimed.attempts,
            lease_gen=claimed.lease_gen,
        )
        stale = claimed.model_copy(update={"heartbeat_at": _STALE_HEARTBEAT})
        ops._conn.execute(
            "UPDATE forge_jobs SET document = ? WHERE job_id = ?",
            (stale.model_dump_json(), job.job_id),
        )
        ops._conn.commit()
    finally:
        ops.close()

    restarted = _ops(tmp_path, lambda *_a, **_k: _report())
    try:
        recovered = restarted.get(job.job_id)
        assert recovered.state is JobState.UNCERTAIN
        assert "reconciled_artifact_found" in recovered.recovery
        assert "src/x.py" in recovered.recovery
        # The artifact is never silently discarded...
        checkpoint = restarted.checkpoints.load(job.job_id, CONTRACT, "src/x.py")
        assert checkpoint is not None and checkpoint.content == "x = 1\n"
        # ...and an expired lease is never assumed to have undone the write.
        assert recovered.report_id == ""
        assert restarted.dispatch_next() is None
    finally:
        restarted.close()
