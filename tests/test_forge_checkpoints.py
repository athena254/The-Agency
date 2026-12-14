"""FM-1: contract-bound substep checkpoints with verified replay (RED first)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from agency.forge import apprentice as apprentice_module
from agency.forge.apprentice import run_apprentice, run_apprentice_edit
from agency.forge.checkpoints import CheckpointStore, content_digest

CONTRACT_A = "a" * 64
CONTRACT_B = "b" * 64
APP_CONTENT = "VALUE = 41\n"
TEST_CONTENT = "import app\n\ndef test_value():\n    assert app.VALUE == 41\n"


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apprentice_module, "_FILE_RETRY_DELAY_S", 0.0)


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-b", "main", str(repo)],
        ["git", "-C", str(repo), "config", "user.email", "t@t.com"],
        ["git", "-C", str(repo), "config", "user.name", "t"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    return repo


class _StubLLM:
    model = "fixture-model"
    provider = "fixture"

    def __init__(self, responses: list[str | Exception]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def generate(self, prompt: str, context: object = None) -> str:
        self.prompts.append(prompt)
        item = self.responses.pop(0) if self.responses else ""
        if isinstance(item, Exception):
            raise item
        return item


def _file(content: str) -> str:
    return json.dumps({"content": content})


def _scaffold(repo: Path, stub: _StubLLM, store: CheckpointStore, *, contract: str = CONTRACT_A):
    return run_apprentice(
        repo,
        [],
        "build a minimal module",
        run_tests_flag=True,
        test_paths=["test_app.py"],
        run_review_flag=False,
        llm=stub,
        acceptance=["The test checks the exact requested value."],
        checkpoint_store=store,
        job_id="job-checkpoints",
        contract_sha256=contract,
        attempt_no=1,
        lease_gen=1,
    )


def _fail_second_file(tmp_path: Path):
    """Attempt 1: app.py completes (parsed), test_app.py never parses."""
    repo = _git_repo(tmp_path)
    db = tmp_path / "forge.db"
    store = CheckpointStore(db)
    stub = _StubLLM([_file(APP_CONTENT), "garbage", "garbage again"])
    report = _scaffold(repo, stub, store)
    assert report.gate == "FAIL"
    assert "test_app.py" in report.failure_detail
    return repo, db, store, stub


# --------------------------------------------------------------------------- #
# Store unit behaviour
# --------------------------------------------------------------------------- #
def test_store_roundtrip_upsert_and_contract_binding(tmp_path: Path) -> None:
    db = tmp_path / "forge.db"
    store = CheckpointStore(db)
    try:
        cp = store.record(
            job_id="job-1",
            contract_sha256=CONTRACT_A,
            step_key="app.py",
            content=APP_CONTENT,
            attempt_no=1,
            lease_gen=3,
        )
        assert cp.content_digest == content_digest(APP_CONTENT)
        assert cp.verified is True
        assert cp.attempt_no == 1 and cp.lease_gen == 3
        loaded = store.load("job-1", CONTRACT_A, "app.py")
        assert loaded is not None and loaded.content == APP_CONTENT
        # Wrong contract / wrong job never match.
        assert store.load("job-1", CONTRACT_B, "app.py") is None
        assert store.load("job-2", CONTRACT_A, "app.py") is None
        # Replay twice / retry-of-retry: upsert same key, still one row.
        store.record(
            job_id="job-1",
            contract_sha256=CONTRACT_A,
            step_key="app.py",
            content=APP_CONTENT,
            attempt_no=2,
            lease_gen=4,
        )
        verified = store.load_verified("job-1", CONTRACT_A)
        assert list(verified) == ["app.py"]
        assert verified["app.py"].attempt_no == 2
        # Unverified rows are stored but never replayable.
        store.record(
            job_id="job-1",
            contract_sha256=CONTRACT_A,
            step_key="test_app.py",
            content=TEST_CONTENT,
            verified=False,
        )
        assert list(store.load_verified("job-1", CONTRACT_A)) == ["app.py"]
        # Bounds: bad contract and oversized content are refused.
        with pytest.raises(ValueError, match="contract_sha256"):
            store.record(job_id="job-1", contract_sha256="short", step_key="x.py", content="x")
        with pytest.raises(ValueError, match="checkpoint"):
            store.record(
                job_id="job-1",
                contract_sha256=CONTRACT_A,
                step_key="big.py",
                content="x" * (1024 * 1024 + 1),
            )
    finally:
        store.close()
    # Restart: a fresh store over the same db file recovers the checkpoint.
    reopened = CheckpointStore(db)
    try:
        assert reopened.load("job-1", CONTRACT_A, "app.py") is not None
    finally:
        reopened.close()


# --------------------------------------------------------------------------- #
# Scaffold replay (apprentice level)
# --------------------------------------------------------------------------- #
def test_scaffold_replays_verified_file_without_llm_call(tmp_path: Path) -> None:
    repo, db, store, _stub1 = _fail_second_file(tmp_path)
    cp = store.load("job-checkpoints", CONTRACT_A, "app.py")
    assert cp is not None and cp.verified is True and cp.content == APP_CONTENT
    store.close()

    # Restart: fresh store instance over the same db file.
    store2 = CheckpointStore(db)
    stub2 = _StubLLM([_file(TEST_CONTENT)])
    try:
        report = _scaffold(repo, stub2, store2)
    finally:
        store2.close()
    assert report.gate == "PASS", report.failure_detail
    # app.py replayed: the LLM was asked only for test_app.py.
    assert len(stub2.prompts) == 1
    assert "NOW WRITE exactly one file: test_app.py" in stub2.prompts[0]
    assert "NOW WRITE exactly one file: app.py" not in stub2.prompts[0]
    worktree = Path(report.worktree_path)
    assert (worktree / "app.py").read_text(encoding="utf-8") == APP_CONTENT
    assert (worktree / "test_app.py").read_text(encoding="utf-8") == TEST_CONTENT


def test_tampered_checkpoint_is_regenerated_not_replayed(tmp_path: Path) -> None:
    repo, db, store, _stub1 = _fail_second_file(tmp_path)
    store.close()
    conn = sqlite3.connect(str(db))
    try:
        (document,) = conn.execute(
            "SELECT document FROM forge_checkpoints WHERE step_key = 'app.py'"
        ).fetchone()
        tampered = json.loads(document)
        tampered["content"] = "VALUE = 999\n"
        conn.execute(
            "UPDATE forge_checkpoints SET document = ? WHERE step_key = 'app.py'",
            (json.dumps(tampered),),
        )
        conn.commit()
    finally:
        conn.close()

    store2 = CheckpointStore(db)
    stub2 = _StubLLM([_file(APP_CONTENT), _file(TEST_CONTENT)])
    try:
        report = _scaffold(repo, stub2, store2)
    finally:
        store2.close()
    assert report.gate == "PASS", report.failure_detail
    # Digest mismatch: regenerated, never the tampered bytes.
    assert len(stub2.prompts) == 2
    assert "NOW WRITE exactly one file: app.py" in stub2.prompts[0]
    assert (Path(report.worktree_path) / "app.py").read_text(encoding="utf-8") == APP_CONTENT


def test_wrong_contract_checkpoint_is_ignored(tmp_path: Path) -> None:
    repo, _db, store, _stub1 = _fail_second_file(tmp_path)
    stub2 = _StubLLM([_file(APP_CONTENT), _file(TEST_CONTENT)])
    try:
        report = _scaffold(repo, stub2, store, contract=CONTRACT_B)
    finally:
        store.close()
    assert report.gate == "PASS", report.failure_detail
    assert len(stub2.prompts) == 2  # nothing replayed across contracts


def test_unverified_checkpoint_is_not_replayed(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    store = CheckpointStore(tmp_path / "forge.db")
    try:
        store.record(
            job_id="job-checkpoints",
            contract_sha256=CONTRACT_A,
            step_key="app.py",
            content="VALUE = 999\n",
            verified=False,
        )
        stub = _StubLLM([_file(APP_CONTENT), _file(TEST_CONTENT)])
        report = _scaffold(repo, stub, store)
    finally:
        store.close()
    assert report.gate == "PASS", report.failure_detail
    assert len(stub.prompts) == 2
    assert (Path(report.worktree_path) / "app.py").read_text(encoding="utf-8") == APP_CONTENT


def test_edit_lane_replays_write_file_checkpoints(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    db = tmp_path / "forge.db"
    edits = json.dumps(
        {
            "edits": [
                {"op": "write_file", "path": "one.py", "content": "ONE = 1\n"},
                {"op": "write_file", "path": "two.py", "content": "TWO = 2\n"},
            ]
        }
    )
    store = CheckpointStore(db)
    stub1 = _StubLLM([edits])
    report1 = run_apprentice_edit(
        repo,
        [],
        "create one.py and two.py",
        llm=stub1,
        run_review_flag=False,
        checkpoint_store=store,
        job_id="job-edit",
        contract_sha256=CONTRACT_A,
        attempt_no=1,
        lease_gen=1,
    )
    assert report1.gate == "PASS", report1.failure_detail
    store.close()

    store2 = CheckpointStore(db)  # restart
    stub2 = _StubLLM([])
    try:
        report2 = run_apprentice_edit(
            repo,
            [],
            "create one.py and two.py",
            branch="attempt-2",
            llm=stub2,
            run_review_flag=False,
            checkpoint_store=store2,
            job_id="job-edit",
            contract_sha256=CONTRACT_A,
            attempt_no=2,
            lease_gen=2,
        )
    finally:
        store2.close()
    assert report2.gate == "PASS", report2.failure_detail
    assert stub2.prompts == []  # replayed: LLM never called
    worktree = Path(report2.worktree_path)
    assert (worktree / "one.py").read_text(encoding="utf-8") == "ONE = 1\n"
    assert (worktree / "two.py").read_text(encoding="utf-8") == "TWO = 2\n"


# --------------------------------------------------------------------------- #
# Orchestration: restart recovery through BlacksmithOps, no duplicate dispatch
# --------------------------------------------------------------------------- #
def _fail_report():
    from datetime import UTC, datetime
    from uuid import uuid4

    from agency.forge.external_agent import ExternalAgentReport
    from agency.forge.inspection import InspectionReport
    from agency.forge.security_scan import SecurityReport

    now = datetime.now(UTC)
    root = "D:/fake"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="b",
        task="t",
        exit_code=1,
        changed_paths=(),
        failure_detail="striker unavailable",
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
        gate="FAIL",
    )


def test_restart_recovery_replays_and_dispatches_once(tmp_path: Path, monkeypatch) -> None:
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    db = tmp_path / "queue.db"
    native_runner = run_apprentice

    def controlled_review(*args, **kwargs):
        return native_runner(*args, run_review_flag=False, **kwargs)

    monkeypatch.setattr(apprentice_module, "run_apprentice", controlled_review)

    def fake_striker(*args, **kwargs):
        return _fail_report()

    # Attempt 1: app.py completes, test_app.py fails; edit-lane retry and the
    # bounded striker fallback also fail, so the job settles FAILED.
    stub1 = _StubLLM([_file(APP_CONTENT), "garbage", "garbage again"])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub1)
    ops1 = BlacksmithOps(db, runner=fake_striker)
    try:
        job = ops1.submit(
            "Build a fixture scaffold",
            "Build the bounded Python fixture",
            str(repo),
            role="apprentice",
            route="trivial",
            scope="code",
            contract_sha256=CONTRACT_A,
            acceptance_ids=("fixture",),
            test_paths=("test_app.py",),
            apprentice_scaffold=True,
        )
        outcome1 = ops1.dispatch_next()
        assert outcome1 is not None and outcome1.job_id == job.job_id
        assert outcome1.state is JobState.FAILED, outcome1.failure_detail
        # Checkpoint survived in the forge db (fresh store, same file).
        probe = CheckpointStore(db)
        try:
            cp = probe.load(job.job_id, CONTRACT_A, "app.py")
            assert cp is not None and cp.verified is True and cp.content == APP_CONTENT
            assert cp.attempt_no == 1 and cp.lease_gen == outcome1.lease_gen
        finally:
            probe.close()
    finally:
        ops1.close()

    # Restart: a fresh BlacksmithOps over the same db replays app.py.
    stub2 = _StubLLM([_file(TEST_CONTENT)])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub2)
    ops2 = BlacksmithOps(db, runner=fake_striker)
    try:
        outcome2 = ops2.dispatch_next()
        assert outcome2 is not None and outcome2.job_id == job.job_id
        assert outcome2.state is JobState.AWAITING_HUMAN, outcome2.failure_detail
        # No LLM call for the replayed file; exactly one for test_app.py.
        assert len(stub2.prompts) == 1
        assert "test_app.py" in stub2.prompts[0]
        # No duplicate successor dispatch after the verdict settles.
        assert ops2.dispatch_next() is None
        assert len(stub2.prompts) == 1
        assert ops2.status().total == 1
    finally:
        ops2.close()
