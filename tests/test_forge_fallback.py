"""Live-fallback contract: apprentice first, striker as fallback (owner ask).

- Striker-only when the job asks for a striker (role=striker): only the
  external runner runs.
- Apprentice-preferred (role=apprentice, the default): the internal lane
  runs first; on infrastructure failure or empty change set it fails over to
  the external striker runner ONCE per job (bounded strike budget) — repeat
  identical striker failures block instead of burning attempts.
- A genuine verdict (tests fail / review rejects with changes present) is
  final: no failover.
- Retries carry the previous attempt's gate breakdown in the work order
  (the apprentice edit lane receives it in its prompt too).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from agency.forge import apprentice as apprentice_module
from agency.forge.assignment_policy import (
    RUNNER_EXTERNAL,
    RUNNER_INTERNAL,
    require_forge_assignment,
)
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

    return ReviewReport(
        report_id=str(uuid4()), created_at=datetime.now(UTC), root=".", gate="PASS", score=5
    )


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
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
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


def test_striker_fallback_bounded_to_one_strike(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM([RuntimeError("503 burst"), RuntimeError("503 burst")])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    calls = []

    def always_fail(*args, **kwargs):
        calls.append(1)
        return _report("FAIL", changed=(), failure="striker exploded")

    ops = BlacksmithOps(tmp_path / "q.db", runner=always_fail, max_retries=2)
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        seen = []
        for _ in range(3):
            done = ops.dispatch_next()
            assert done is not None
            seen.append((done.state, len(calls)))
        # attempt 1: apprentice infra -> 1 strike. attempts 2-3: no more strikes.
        assert seen[0][1] == 1
        assert seen[1][1] == 1
        assert seen[2][0] is JobState.BLOCKED
        assert seen[2][1] == 1
    finally:
        ops.close()


def test_retry_prompt_carries_previous_gate_breakdown(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    stub = _StubLLM(
        [
            _edits([_patch_edit()]),
            _edits([_patch_edit()]),
        ]
    )
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())

    def fail_once(*args, **kwargs):
        return _report("FAIL", changed=("greet.py",), failure="tests failed")

    ops = BlacksmithOps(tmp_path / "q.db", runner=fail_once, max_retries=2)
    try:
        # attempt 1: apprentice verdict FAIL with changes (no strike: genuine
        # verdict since changed_paths non-empty and not infra) — use a direct
        # failing edit instead: make the test file fail.
        (repo / "test_greet.py").write_text(
            "from greet import greet\n\ndef test_greet():\n    assert greet('a') == 'WRONG'\n",
            encoding="utf-8",
        )
        import subprocess

        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo), "commit", "-m", "t"], check=True, capture_output=True
        )
        ops.submit(
            "add farewell",
            "add farewell",
            str(repo),
            role="apprentice",
            route="standard",
            test_paths=("test_greet.py",),
            # Trusted in-process fixture: explicit scope keeps this verdict-path
            # test independent of intake derivation (code test-paths with no
            # contract now correctly BLOCK at dispatch under FGA-3).
            scope="docs",
        )
        first = ops.dispatch_next()
        assert first is not None and first.state is JobState.FAILED
        assert "tests=FAIL" in first.failure_detail
        second = ops.dispatch_next()
        assert second is not None
        # second attempt's apprentice prompt must carry the retry learning
        assert len(stub.prompts) >= 2
        assert "RETRY" in stub.prompts[-1] or "previous attempt" in stub.prompts[-1]
        assert "tests=FAIL" in stub.prompts[-1]
    finally:
        ops.close()


def _apprentice_lane_boom(*args, **kwargs):
    raise RuntimeError("apprentice lane exploded")


def _apprentice_lane_refused(*args, **kwargs):
    # Real policy seam: an apprentice is bound to the internal runner, so
    # requiring the external runner is refused (wrong_runner).
    require_forge_assignment(role="apprentice", runner_kind=RUNNER_EXTERNAL)


def test_apprentice_exception_fails_over_to_striker(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", _apprentice_lane_boom)
    calls = []
    strike_report = _report()
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, strike_report))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None
        assert len(calls) == 1  # striker ran as fallback after the lane raised
        assert done.report_id == strike_report.report_id
        assert done.state is JobState.AWAITING_HUMAN
    finally:
        ops.close()


def test_apprentice_and_striker_exceptions_fail_honestly(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", _apprentice_lane_boom)
    calls = []

    def striker_boom(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("striker exploded")

    ops = BlacksmithOps(tmp_path / "q.db", runner=striker_boom)
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.FAILED
        assert len(calls) == 1  # exactly one bounded striker attempt, no loop
        assert "apprentice lane exploded" in done.failure_detail
        assert "striker exploded" in done.failure_detail
    finally:
        ops.close()


def test_apprentice_exception_fallback_bounded_to_one_strike(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", _apprentice_lane_boom)
    calls = []

    def always_fail(*args, **kwargs):
        calls.append(1)
        return _report("FAIL", changed=(), failure="striker exploded")

    ops = BlacksmithOps(tmp_path / "q.db", runner=always_fail, max_retries=2)
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        first = ops.dispatch_next()
        assert first is not None and len(calls) == 1
        assert "apprentice_fallback" in first.failure_detail
        second = ops.dispatch_next()
        assert second is not None and second.state is JobState.FAILED
        assert len(calls) == 1  # strike already spent: no second fallback
        assert "apprentice lane exploded" in second.failure_detail
        third = ops.dispatch_next()
        assert third is not None and third.state is JobState.BLOCKED
        assert len(calls) == 1
    finally:
        ops.close()


def test_apprentice_assignment_refused_blocks_without_striker(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", _apprentice_lane_refused)
    calls = []
    strike_report = _report()
    ops = BlacksmithOps(tmp_path / "q.db", runner=_striker_stub(calls, strike_report))
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED, done
        assert calls == []  # policy refusal: the striker fallback must not run
        assert "wrong_runner" in done.failure_detail
    finally:
        ops.close()


def test_striker_assignment_refused_fallback_blocks_not_failed(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", _apprentice_lane_boom)
    calls = []

    def striker_refused(*args, **kwargs):
        calls.append(1)
        # Real policy seam: a striker is bound to the external runner, so
        # requiring the internal runner is refused (wrong_runner).
        require_forge_assignment(role="striker", runner_kind=RUNNER_INTERNAL)

    ops = BlacksmithOps(tmp_path / "q.db", runner=striker_refused)
    try:
        ops.submit("add farewell", "add farewell", str(repo), role="apprentice", route="standard")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED, done
        assert len(calls) == 1  # the fallback was attempted exactly once
        assert "wrong_runner" in done.failure_detail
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
            # Trusted in-process fixture: see scope rationale above.
            scope="docs",
        )
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.FAILED
        assert calls == []  # verdict is final, striker not burned
    finally:
        ops.close()
