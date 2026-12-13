"""Live-fallback contract: apprentice first, striker as fallback (owner ask).

- Striker-only when the job asks for a striker (role=striker): only the
  external runner runs.
- Apprentice-preferred (role=apprentice, the default): the internal lane
  runs first; on infrastructure failure or empty change set it fails over to
  the external striker runner in the same dispatch.
- A genuine verdict (tests fail / review rejects with changes present) is
  final: no failover.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from agency.forge import apprentice as apprentice_module
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport


class _StubLLM:
    model = "fixture-model"
    provider = "fixture"

    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    async def generate(self, prompt, context=None):
        self.prompts.append(prompt)
        item = self.responses.pop(0) if self.responses else ""
        if isinstance(item, Exception):
            raise item
        return item


def _report(gate="PASS", *, changed=("src/x.py",), failure=""):
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0 if gate == "PASS" else 1,
        changed_paths=changed,
        failure_detail=failure,
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=1,
            skipped_files=0,
        ),
        gate=gate,
    )


def _pass_review():
    from agency.forge.reviewer import ReviewReport

    return ReviewReport(report_id=str(uuid4()), created_at=datetime.now(UTC), root=".", gate="PASS", score=5)


def _edits(edits):
    return json.dumps({"edits": edits})


def _patch_edit():
    return {
        "op": "patch",
        "path": "greet.py",
        "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
        "new_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\ndef farewell(name: str) -> str:\n    return f'Goodbye, {name}!'",
    }


def _repo(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-b", "main", str(repo)],
        ["git", "-C", str(repo), "config", "user.email", "t@t.com"],
        ["git", "-C", str(repo), "config", "user.name", "t"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    (repo / "greet.py").write_text(
        "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    return repo


def _striker_stub(calls, report):
    def runner(*args, **kwargs):
        calls.append((args, kwargs))
        return report

    return runner


def test_apprentice_pass_no_striker(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM([_edits([_patch_edit()])])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, _report()))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN, done.failure_detail
        assert calls == []
    finally:
        ops.close()


def test_apprentice_infra_failure_fails_over_to_striker(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM([RuntimeError("503 burst"), RuntimeError("503 burst")])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []
    strike_report = _report()
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, strike_report))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None
        assert len(calls) == 1  # striker ran as fallback
        assert done.report_id == strike_report.report_id
        assert done.state in (JobState.PASSED, JobState.AWAITING_HUMAN)
    finally:
        ops.close()


def test_apprentice_empty_changes_fail_over(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM(["not json", "still not json"])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, _report()))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None
        assert len(calls) == 1
    finally:
        ops.close()


def test_striker_only_when_asked(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM([_edits([_patch_edit()])])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, _report()))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="striker", route="standard")
        done = ops.dispatch_next()
        assert done is not None
        assert len(calls) == 1
        assert stub.prompts == []  # apprentice never ran
    finally:
        ops.close()


def test_genuine_verdict_no_failover(tmp_path, monkeypatch):
    import subprocess

    repo = _repo(tmp_path)
    (repo / "greet.py").write_text("def greet(name):\n    return 'x'\n", encoding="utf-8")
    (repo / "test_greet.py").write_text(
        "from greet import greet\n\ndef test_greet():\n    assert greet('a') == 'x'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "x"], check=True, capture_output=True)
    stub = _StubLLM(
        [
            _edits(
                [
                    {
                        "op": "patch",
                        "path": "greet.py",
                        "old_string": "def greet(name):\n    return 'x'",
                        "new_string": "def greet(name):\n    return 'wrong'",
                    }
                ]
            )
        ]
    )
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, _report()))
    try:
        ops.submit(
            "break greet",
            "change greet return",
            str(repo),
            role="apprentice",
            route="standard",
            test_paths=("test_greet.py",),
        )
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.FAILED
        assert calls == []  # verdict is final, striker not burned
    finally:
        ops.close()
