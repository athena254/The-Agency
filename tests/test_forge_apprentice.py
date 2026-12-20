"""Hermetic tests for the apprentice builder and the language-gap fixes."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from agency.forge import apprentice as apprentice_module
from agency.forge.apprentice import (
    _FILE_CONTRACT,
    _OUTPUT_CONTRACT,
    _parse_content,
    _parse_edits,
    _parse_files,
    detect_apprentice_language,
    run_apprentice,
    run_apprentice_edit,
)
from agency.forge.external_agent import TokenUsage
from agency.forge.reviewer import _lint_check
from agency.forge.smoke import build_command

_LLM_ENV_PREFIXES = ("AGENCY_LLM_", "LLM_", "OPENAI_", "GOOGLE_API_KEY")


@pytest.fixture(autouse=True)
def _blank_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith(_LLM_ENV_PREFIXES):
            monkeypatch.setenv(name, "")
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
    """Answers per-file calls in sequence (one file per apprentice call)."""

    model = "fixture-scaffold-model"
    provider = "fixture"

    def __init__(self, responses: list[str | Exception], usage: list[object] | None = None) -> None:
        self.responses = list(responses)
        self.usage = list(usage) if usage is not None else []
        self.prompts: list[str] = []

    async def generate(self, prompt: str, context: object = None, usage_sink: object = None) -> str:
        self.prompts.append(prompt)
        if callable(usage_sink) and self.usage:
            usage_sink(self.usage.pop(0))
        item = self.responses.pop(0) if self.responses else ""
        if isinstance(item, Exception):
            raise item
        return item


def _file(content: str) -> str:
    return json.dumps({"content": content})


def test_parse_files_accepts_plain_and_fenced_json() -> None:
    plain = '{"files": [{"path": "a.py", "content": "x = 1"}], "summary": "one file"}'
    assert _parse_files(plain) == [("a.py", "x = 1")]
    fenced = "```json\n" + plain + "\n```"
    assert _parse_files(fenced) == [("a.py", "x = 1")]


@pytest.mark.parametrize(
    "bad",
    [
        "no json here",
        '{"files": []}',
        '{"files": [{"path": "a.py"}]}',
        '{"files": [{"path": "", "content": "x"}]}',
        "[]",
    ],
)
def test_parse_files_rejects_malformed_answers(bad: str) -> None:
    assert _parse_files(bad) is None


def test_parse_content_accepts_plain_and_fenced_json() -> None:
    assert _parse_content('{"content": "x = 1\\n"}') == "x = 1\n"
    assert _parse_content('```json\n{"content": "x"}\n```') == "x"
    assert _parse_content("no json") is None
    assert _parse_content('{"content": ""}') is None


def test_parse_content_skips_prose_braces_and_finds_json_object() -> None:
    # SG-2: reasoning prose around (and before) the JSON object must not sink
    # the parse; a valid-JSON object with the wrong shape is skipped too.
    wrapped = (
        "Let me think about {the shortener} carefully... "
        '{"note": "draft"}\n' + _file("x = 1\n") + "\nTrailing reasoning {with} braces } here."
    )
    assert _parse_content(wrapped) == "x = 1\n"


def test_parse_files_skips_prose_and_salvages_valid_items() -> None:
    # SG-2: one malformed item must not sink the valid items in the same list.
    payload = json.dumps(
        {
            "files": [
                {"path": "a.py", "content": "x = 1"},
                {"path": "b.py"},
                {"bad": 1},
                {"path": "c.py", "content": "y = 2"},
            ]
        }
    )
    wrapped = "Reasoning {step 1} first...\n" + payload + "\n{done}"
    assert _parse_files(wrapped) == [("a.py", "x = 1"), ("c.py", "y = 2")]


def test_apprentice_scaffold_accepts_prose_wrapped_test_file(tmp_path: Path) -> None:
    # SG-2 live shape: app.py parses, test_app.py arrives wrapped in prose.
    repo = _git_repo(tmp_path)
    prose_test = (
        "I need tests {draft} covering the roundtrip...\n"
        + _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n")
        + "\nThat covers it {ok}"
    )
    stub = _StubLLM([_file("VALUE = 41\n"), prose_test])
    report = run_apprentice(
        repo,
        ["unused"],
        "build a minimal module",
        run_tests_flag=True,
        test_paths=["test_app.py"],
        run_review_flag=False,
        llm=stub,
    )
    assert report.gate == "PASS", report.failure_detail
    assert set(report.changed_paths) == {"app.py", "test_app.py", "server.py"}
    assert len(stub.prompts) == 2


def test_output_contract_is_binding_in_prompt() -> None:
    assert "ONLY one JSON object" in _OUTPUT_CONTRACT
    assert '"files"' in _OUTPUT_CONTRACT
    assert '"content"' in _FILE_CONTRACT


def test_file_plans_cover_all_languages() -> None:
    assert set(apprentice_module.FILE_PLANS) == {"rust", "go", "python", "node"}


def test_detect_apprentice_language_from_manifests(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    assert detect_apprentice_language(tmp_path) == "rust"
    (tmp_path / "Cargo.toml").unlink()
    (tmp_path / "go.mod").write_text("module x\n", encoding="utf-8")
    assert detect_apprentice_language(tmp_path) == "go"
    (tmp_path / "go.mod").unlink()
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    assert detect_apprentice_language(tmp_path) == "node"
    (tmp_path / "package.json").unlink()
    assert detect_apprentice_language(tmp_path) == "python"


def test_apprentice_pass_path_builds_and_gates(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ]
    )
    report = run_apprentice(
        repo,
        ["unused"],
        "build a minimal module",
        run_tests_flag=True,
        test_paths=["test_app.py"],
        run_review_flag=False,
        llm=stub,
        acceptance=["The test checks the exact requested value."],
    )
    assert report.gate == "PASS", report.failure_detail
    assert report.tests is not None and report.tests.gate == "PASS"
    assert set(report.changed_paths) == {"app.py", "test_app.py", "server.py"}
    assert report.command == ("apprentice", stub.model)
    assert report.model_applied == stub.model
    assert report.worker_provider == stub.provider
    assert "apprentice_generated" in report.caveats
    assert "review_not_run" in report.caveats
    # per-file protocol: exactly one planned file per call
    assert len(stub.prompts) == 2
    assert "NOW WRITE exactly one file: app.py" in stub.prompts[0]
    assert "NOW WRITE exactly one file: test_app.py" in stub.prompts[1]
    assert all("build a minimal module" in prompt for prompt in stub.prompts)
    assert all("The test checks the exact requested value." in prompt for prompt in stub.prompts)


def test_apprentice_does_not_overwrite_an_existing_scaffold(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    stub = _StubLLM([])
    report = run_apprentice(repo, [], "scaffold", llm=stub)
    assert report.gate == "FAIL"
    assert "would overwrite existing file: app.py" in report.failure_detail
    assert not stub.prompts


def test_blacksmith_can_dispatch_internal_apprentice_scaffold(tmp_path: Path, monkeypatch) -> None:
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    stub = _StubLLM([_file("VALUE = 41\n"), _file("def test_result():\n    assert True\n")])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    native_runner = run_apprentice

    def controlled_review(*args, **kwargs):
        return native_runner(*args, run_review_flag=False, **kwargs)

    monkeypatch.setattr(apprentice_module, "run_apprentice", controlled_review)

    ops = BlacksmithOps(tmp_path / "queue.db")
    try:
        job = ops.submit(
            "Build a fixture scaffold",
            "Build the bounded Python fixture",
            str(repo),
            role="apprentice",
            route="trivial",
            scope="code",
            contract_sha256="a" * 64,
            acceptance_ids=("fixture",),
            test_paths=("test_app.py",),
            apprentice_scaffold=True,
        )
        outcome = ops.dispatch_next()
        assert outcome is not None and outcome.job_id == job.job_id
        assert outcome.state is JobState.AWAITING_HUMAN
        evidence = ops.evidence.load(outcome.report_id)
        assert evidence is not None and evidence.command == ("apprentice", stub.model)
    finally:
        ops.close()


def test_apprentice_language_kwarg_overrides_empty_repo(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)  # empty repo: detection would say python
    stub = _StubLLM(
        [
            _file('[package]\nname = "shorty"\nedition = "2021"\n'),
            _file("pub struct Shortener;\n"),
        ]
    )
    report = run_apprentice(
        repo, ["unused"], "task", language="rust", run_review_flag=False, llm=stub
    )
    assert report.gate == "PASS", report.failure_detail
    # src/main.rs is factory-static: exactly two LLM calls, three files
    assert len(stub.prompts) == 2
    assert "NOW WRITE exactly one file: Cargo.toml" in stub.prompts[0]
    assert "NOW WRITE exactly one file: src/lib.rs" in stub.prompts[1]
    assert set(report.changed_paths) == {"Cargo.toml", "src/lib.rs", "src/main.rs"}
    from agency.forge.apprentice import STATIC_FILES

    assert STATIC_FILES[("rust", "src/main.rs")].startswith("use shorty::Shortener;")


def test_apprentice_fail_closed_on_unparsable_answer(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    report = run_apprentice(
        repo, ["unused"], "task", run_review_flag=False, llm=_StubLLM(["I cannot comply"])
    )
    assert report.gate == "FAIL"
    assert "unparsable" in report.failure_detail
    assert "app.py" in report.failure_detail  # the first planned python file


def test_apprentice_fail_closed_on_llm_error(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    report = run_apprentice(
        repo,
        ["unused"],
        "task",
        run_review_flag=False,
        llm=_StubLLM([RuntimeError("429 burst"), RuntimeError("503 burst")]),
    )
    assert report.gate == "FAIL"
    assert "LLM call failed" in report.failure_detail


def test_apprentice_recovers_from_one_bad_file_answer(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            "garbage no json",
            _file("VALUE = 7\n"),
            _file("import app\n\ndef test_v():\n    assert app.VALUE == 7\n"),
        ]
    )
    report = run_apprentice(repo, ["unused"], "task", run_review_flag=False, llm=stub)
    assert report.gate == "PASS", report.failure_detail


def test_apprentice_fail_closed_without_llm(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: None)
    report = run_apprentice(repo, ["unused"], "task", run_review_flag=False)
    assert report.gate == "FAIL"
    assert "no apprentice LLM configured" in report.failure_detail


def test_apprentice_failing_tests_feed_the_retry_tail(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 1\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 2\n"),
        ]
    )
    report = run_apprentice(
        repo,
        ["unused"],
        "task",
        run_tests_flag=True,
        test_paths=["test_app.py"],
        run_review_flag=False,
        llm=stub,
    )
    assert report.gate == "FAIL"
    assert report.tests is not None and report.tests.gate == "FAIL"
    assert "test output tail" in report.failure_detail


def test_apprentice_refuses_protected_paths(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    monkeypatch.setattr(apprentice_module, "FILE_PLANS", {"python": ((".env", "protected probe"),)})
    report = run_apprentice(
        repo, ["unused"], "task", run_review_flag=False, llm=_StubLLM([_file("SECRET=1")])
    )
    assert report.gate == "FAIL"
    assert "refused" in report.failure_detail


# --------------------------------------------------------------------------- #
# language-gap fixes: lint beyond Python, smoke beyond python/npm
# --------------------------------------------------------------------------- #
def test_lint_check_covers_non_python_code(tmp_path: Path) -> None:
    go_file = tmp_path / "main.go"
    go_file.write_text("package main\n" + "x := 1 // " + "a" * 140 + "\n", encoding="utf-8")
    findings = _lint_check(tmp_path, "main.go")
    rules = {f.rule_id for f in findings}
    assert "LINT001" in rules  # long line flagged for Go too
    (tmp_path / "main.rs").write_text("fn main() {} \n", encoding="utf-8")
    rust_rules = {f.rule_id for f in _lint_check(tmp_path, "main.rs")}
    assert "LINT003" in rust_rules  # trailing whitespace
    (tmp_path / "lib.rs").write_text('let s = "x";\n', encoding="utf-8")
    assert _lint_check(tmp_path, "lib.rs") == []


def test_smoke_build_command_per_language(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    assert build_command(tmp_path, 8080) == ["cargo", "run", "--quiet"]
    (tmp_path / "Cargo.toml").unlink()

    (tmp_path / "go.mod").write_text("module x\n", encoding="utf-8")
    (tmp_path / "main.go").write_text("package main\n", encoding="utf-8")
    (tmp_path / "shorty.go").write_text("package main\n", encoding="utf-8")
    assert build_command(tmp_path, 8080) == ["go", "run", "."]
    (tmp_path / "go.mod").unlink()
    (tmp_path / "main.go").unlink()
    (tmp_path / "shorty.go").unlink()

    (tmp_path / "server.py").write_text("import app\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    import sys as _sys

    assert build_command(tmp_path, 8080) == [_sys.executable, "server.py"]
    (tmp_path / "server.py").unlink()
    (tmp_path / "app.py").unlink()

    (tmp_path / "package.json").write_text(
        '{"scripts": {"test": "node --test test/app.test.ts"}}', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "server.ts").write_text(
        'import { createHandler } from "./app.ts";\n', encoding="utf-8"
    )
    (tmp_path / "src" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
    assert build_command(tmp_path, 8080) == ["node", "src/server.ts"]

    (tmp_path / "package.json").write_text(
        '{"scripts": {"start": "node build.js"}}', encoding="utf-8"
    )
    cmd = build_command(tmp_path, 8080)
    npm = "npm.cmd" if os.name == "nt" else "npm"
    assert cmd[0] == npm and cmd[1] == "run"


# --------------------------------------------------------------------------- #
# Apprentice-only: LLM -> bounded edits for non-scaffold work; no strikers
# --------------------------------------------------------------------------- #
def _edits_json(edits: list) -> str:
    return json.dumps({"edits": edits})


def test_parse_edits_accepts_write_and_patch() -> None:
    raw = _edits_json(
        [
            {"op": "write_file", "path": "new.py", "content": "x = 1\n"},
            {"op": "patch", "path": "a.py", "old_string": "y = 1", "new_string": "y = 2"},
        ]
    )
    assert _parse_edits(raw) == [
        {"op": "write_file", "path": "new.py", "content": "x = 1\n"},
        {"op": "patch", "path": "a.py", "old_string": "y = 1", "new_string": "y = 2"},
    ]
    assert _parse_edits("no json") is None
    assert _parse_edits('{"edits": []}') is None
    assert _parse_edits('{"edits": [{"op": "shell", "path": "a.py"}]}') is None


def test_apprentice_edit_applies_llm_patch(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    (repo / "greet.py").write_text(
        "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "greet"], check=True, capture_output=True
    )
    stub = _StubLLM(
        [
            _edits_json(
                [
                    {
                        "op": "patch",
                        "path": "greet.py",
                        "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
                        "new_string": (
                            "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\n"
                            "def farewell(name: str) -> str:\n    return f'Goodbye, {name}!'"
                        ),
                    }
                ]
            )
        ]
    )
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(
        repo,
        [],
        "add farewell",
        llm=stub,
        run_tests_flag=False,
        run_review_flag=True,
    )
    assert report.gate == "PASS", report.failure_detail
    assert report.role == "apprentice"
    assert report.changed_paths == ("greet.py",)
    assert "farewell" in stub.prompts[0]
    assert "greet.py" in stub.prompts[0]


def _pass_review():
    from datetime import UTC, datetime
    from uuid import uuid4

    from agency.forge.reviewer import ReviewReport

    return ReviewReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=".",
        gate="PASS",
        score=5,
    )


def test_apprentice_edit_strips_bom_head_patch(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    (repo / "greet.py").write_bytes(
        b"\xef\xbb\xbfdef greet(name: str) -> str:\r\n    return f'Hello, {name}!'\r\n"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "bom"], check=True, capture_output=True)
    stub = _StubLLM(
        [
            _edits_json(
                [
                    {
                        "op": "patch",
                        "path": "greet.py",
                        "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
                        "new_string": (
                            "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\n"
                            "def farewell(name: str) -> str:\n    return f'Goodbye, {name}!'"
                        ),
                    }
                ]
            )
        ]
    )
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(repo, [], "add farewell", llm=stub, run_review_flag=True)
    assert report.gate == "PASS", report.failure_detail


def test_apprentice_edit_fails_closed_on_unparsable(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    report = run_apprentice_edit(
        repo, [], "task", llm=_StubLLM(["I cannot comply"]), run_review_flag=False
    )
    assert report.gate == "FAIL"
    assert "unparsable" in report.failure_detail


def test_striker_job_runs_striker_only_when_asked(tmp_path: Path, monkeypatch) -> None:
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    launched: list[str] = []

    def fake_striker(*args, **kwargs):
        launched.append("external")
        return _fake_report()

    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    stub = _StubLLM([_edits_json([])])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    ops = BlacksmithOps(tmp_path / "queue.db", runner=fake_striker)
    try:
        job = ops.submit(
            "Code: add farewell",
            "add farewell to greet.py",
            str(repo),
            role="striker",
            route="standard",
            scope="docs",
        )
        outcome = ops.dispatch_next()
        assert outcome is not None and outcome.job_id == job.job_id
        assert outcome.state in (JobState.AWAITING_HUMAN, JobState.PASSED), outcome.failure_detail
        assert launched == ["external"]
        assert stub.prompts == []  # apprentice never ran
    finally:
        ops.close()


def _fake_report():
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
        exit_code=0,
        changed_paths=("greet.py",),
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=1,
            skipped_files=0,
        ),
        gate="PASS",
    )


def test_apprentice_standard_job_dispatches_internally(tmp_path: Path, monkeypatch) -> None:
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    (repo / "greet.py").write_text(
        "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "greet"], check=True, capture_output=True
    )

    stub = _StubLLM(
        [
            _edits_json(
                [
                    {
                        "op": "patch",
                        "path": "greet.py",
                        "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
                        "new_string": (
                            "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\n"
                            "def farewell(name: str) -> str:\n    return f'Goodbye, {name}!'"
                        ),
                    }
                ]
            )
        ]
    )
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    # Production path: no injected runner -> internal apprentice edit lane.
    ops = BlacksmithOps(tmp_path / "queue.db")
    try:
        job = ops.submit(
            "Code: add farewell",
            "add farewell to greet.py",
            str(repo),
            role="apprentice",
            route="standard",
            scope="docs",
        )
        outcome = ops.dispatch_next()
        assert outcome is not None and outcome.job_id == job.job_id
        assert outcome.state is JobState.AWAITING_HUMAN, outcome.failure_detail
        assert stub.prompts  # internal LLM was driven
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# Fix C: submit_once scaffold + CLI submit/dispatch without --command
# --------------------------------------------------------------------------- #
def test_submit_once_apprentice_scaffold_replays_one_job(tmp_path: Path) -> None:
    from agency.forge.orchestration import BlacksmithOps

    repo = _git_repo(tmp_path)
    ops = BlacksmithOps(tmp_path / "queue.db")
    try:
        job, replayed = ops.submit_once(
            request_key="req-scaffold-1",
            fingerprint="fp-scaffold-1",
            title="Build a fixture scaffold",
            task="Build the bounded Python fixture",
            repo=str(repo),
            scope="code",
            test_paths=("test_app.py",),
            apprentice_scaffold=True,
        )
        assert replayed is False
        assert job.apprentice_scaffold is True
        assert job.role == "apprentice"
        assert job.route == "trivial"
        assert job.job_class == "trivial"

        again, replayed_again = ops.submit_once(
            request_key="req-scaffold-1",
            fingerprint="fp-scaffold-1",
            title="Build a fixture scaffold",
            task="Build the bounded Python fixture",
            repo=str(repo),
            scope="code",
            test_paths=("test_app.py",),
            apprentice_scaffold=True,
        )
        assert replayed_again is True
        assert again.job_id == job.job_id
        assert ops.status().total == 1
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# Native apprentice usage: only what the LLM reported reaches the report
# --------------------------------------------------------------------------- #


class _NoSinkLLM:
    """Duck-typed LLM without a usage_sink parameter (older/custom adapters)."""

    model = "no-sink-model"
    provider = "fixture"

    async def generate(self, prompt: str) -> str:
        return _edits_json([{"op": "write_file", "path": "app.py", "content": "VALUE = 3\n"}])


def test_apprentice_records_reported_usage(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ],
        usage=[
            {"prompt_tokens": 10, "completion_tokens": 3, "cost_usd": 0.25},
            {"prompt_tokens": 20, "completion_tokens": 7},
        ],
    )
    report = run_apprentice(
        repo,
        ["unused"],
        "build a minimal module",
        run_tests_flag=True,
        test_paths=["test_app.py"],
        run_review_flag=False,
        llm=stub,
    )
    assert report.gate == "PASS", report.failure_detail
    assert report.token_usage == TokenUsage(prompt_tokens=30, completion_tokens=10, cost_usd=0.25)


def test_apprentice_unreported_usage_stays_none(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ],
        usage=[None, {"unreported": "shape"}],
    )
    report = run_apprentice(repo, ["unused"], "build", run_review_flag=False, llm=stub)
    assert report.gate == "PASS", report.failure_detail
    assert report.token_usage is None


def test_apprentice_ignores_invalid_usage_payloads(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ],
        usage=[
            {"prompt_tokens": True, "completion_tokens": -2},
            "not-a-dict",
        ],
    )
    report = run_apprentice(repo, ["unused"], "build", run_review_flag=False, llm=stub)
    assert report.gate == "PASS", report.failure_detail
    # Bools and negatives are not counts, and odd payloads never raise.
    assert report.token_usage is None


def test_usage_meter_keeps_only_reported_parts() -> None:
    meter = apprentice_module._UsageMeter()
    for payload in (
        None,
        "not-a-dict",
        {"prompt_tokens": True, "completion_tokens": -2},
        {"cost_usd": float("nan")},
    ):
        meter.record(payload)
    assert meter.usage() is None
    meter.record({"prompt_tokens": 4, "cost_usd": 0.5})
    assert meter.usage() == TokenUsage(prompt_tokens=4, cost_usd=0.5)


def test_apprentice_failed_run_keeps_reported_usage(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [_file("VALUE = 41\n"), "prose", "prose"],
        usage=[{"prompt_tokens": 5, "completion_tokens": 1}] * 3,
    )
    report = run_apprentice(repo, ["unused"], "build", run_review_flag=False, llm=stub)
    assert report.gate == "FAIL"
    # Usage is recorded on the failure path too - it was really spent.
    assert report.token_usage == TokenUsage(prompt_tokens=15, completion_tokens=3)


def test_apprentice_edit_records_reported_usage(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    stub = _StubLLM(
        [_edits_json([{"op": "write_file", "path": "app.py", "content": "VALUE = 2\n"}])],
        usage=[{"prompt_tokens": 9, "completion_tokens": 4}],
    )
    report = run_apprentice_edit(repo, [], "bump value", run_review_flag=False, llm=stub)
    assert report.gate == "PASS", report.failure_detail
    assert report.token_usage == TokenUsage(prompt_tokens=9, completion_tokens=4)


def test_apprentice_edit_works_without_a_usage_sink(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    report = run_apprentice_edit(repo, [], "bump", run_review_flag=False, llm=_NoSinkLLM())
    assert report.gate == "PASS", report.failure_detail
    assert report.token_usage is None


def test_submit_once_scaffold_guard_rejects_without_tests(tmp_path: Path) -> None:
    from agency.forge.orchestration import BlacksmithOps

    repo = _git_repo(tmp_path)
    ops = BlacksmithOps(tmp_path / "queue.db")
    try:
        with pytest.raises(ValueError, match=".*"):
            ops.submit_once(
                request_key="req-scaffold-bad-tests",
                fingerprint="fp-scaffold-bad-tests",
                title="Build a fixture scaffold",
                task="Build the bounded Python fixture",
                repo=str(repo),
                scope="code",
                test_paths=(),
                apprentice_scaffold=True,
            )
        assert ops.status().total == 0

        with pytest.raises(ValueError, match=".*"):
            ops.submit_once(
                request_key="req-scaffold-bad-scope",
                fingerprint="fp-scaffold-bad-scope",
                title="Build a fixture scaffold",
                task="Build the bounded Python fixture",
                repo=str(repo),
                scope="docs",
                test_paths=("test_app.py",),
                apprentice_scaffold=True,
            )
        assert ops.status().total == 0
    finally:
        ops.close()


def test_cli_submit_and_dispatch_apprentice_scaffold_without_command(
    tmp_path: Path, monkeypatch
) -> None:
    from typer.testing import CliRunner

    from agency.cli.main import app
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _git_repo(tmp_path)
    db = tmp_path / "queue.db"
    runner = CliRunner()

    submit_result = runner.invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "Build a fixture scaffold",
            "--task",
            "Build the bounded Python fixture",
            "--repo",
            str(repo),
            "--db",
            str(db),
            "--class",
            "trivial",
            "--apprentice-scaffold",
            "--scope",
            "code",
            "--contract-sha256",
            "a" * 64,
            "--acceptance-ids",
            "fixture",
            "--test-paths",
            "test_app.py",
            "--acceptance",
            "the value is checked",
        ],
    )
    assert submit_result.exit_code == 0, submit_result.output

    ops = BlacksmithOps(db)
    try:
        jobs = ops.status().recent
        assert len(jobs) == 1
        job = jobs[0]
        assert job.apprentice_scaffold is True
        assert job.role == "apprentice"
        assert job.route == "trivial"
        assert job.scope == "code"
        assert job.contract_sha256 == "a" * 64
        assert job.acceptance_ids == ("fixture",)
        assert job.model == ""
        job_id = job.job_id
    finally:
        ops.close()

    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ]
    )
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    native_runner = run_apprentice

    def controlled_review(*args, **kwargs):
        return native_runner(*args, run_review_flag=False, **kwargs)

    monkeypatch.setattr(apprentice_module, "run_apprentice", controlled_review)

    dispatch_result = runner.invoke(app, ["forge", "dispatch", "--db", str(db)])
    assert dispatch_result.exit_code == 0, dispatch_result.output
    # Internal lane only: the stub was driven, the external runner never was.
    assert len(stub.prompts) == 2

    ops = BlacksmithOps(db)
    try:
        dispatched = ops.get(job_id)
        assert dispatched.state is JobState.AWAITING_HUMAN
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# Edit lane: multi-file creation via the bounded file phase ({"files": [...]})
# --------------------------------------------------------------------------- #
def _files_json(files: list[tuple[str, str]]) -> str:
    return json.dumps({"files": [{"path": path, "content": content} for path, content in files]})


def test_apprentice_edit_creates_files_via_file_phase(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    new_files = [
        ("components/go/go.mod", "module example\n\ngo 1.22\n"),
        ("components/go/main.go", "package main\n\nfunc main() {}\n"),
        ("components/go/main_test.go", "package main\n"),
    ]
    stub = _StubLLM(
        [
            "I will create the Go component by writing several files now...",
            _files_json(new_files),
        ]
    )
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(
        repo,
        [],
        "create a Go component with go.mod, main.go and main_test.go",
        llm=stub,
        run_review_flag=True,
    )
    assert report.gate == "PASS", report.failure_detail
    assert set(report.changed_paths) == {path for path, _content in new_files}
    assert len(stub.prompts) == 2
    assert "EVERY file" in stub.prompts[1]
    assert '"files"' in stub.prompts[1]


def test_apprentice_edit_patch_still_single_call(tmp_path: Path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    (repo / "greet.py").write_text(
        "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "greet"], check=True, capture_output=True
    )
    stub = _StubLLM(
        [
            _edits_json(
                [
                    {
                        "op": "patch",
                        "path": "greet.py",
                        "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
                        "new_string": (
                            "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\n"
                            "def farewell(name: str) -> str:\n    return f'Goodbye, {name}!'"
                        ),
                    }
                ]
            )
        ]
    )
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(repo, [], "add farewell", llm=stub, run_review_flag=True)
    assert report.gate == "PASS", report.failure_detail
    assert report.changed_paths == ("greet.py",)
    assert len(stub.prompts) == 1


def test_apprentice_edit_fails_when_both_phases_unparsable(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            "reasoning prose with no JSON at all",
            "more prose, still no JSON",
            "final prose answer, no JSON either",
        ]
    )
    report = run_apprentice_edit(
        repo, [], "create several new files", llm=stub, run_review_flag=False
    )
    assert report.gate == "FAIL"
    assert "unparsable" in report.failure_detail
    assert len(stub.prompts) <= 4


# --------------------------------------------------------------------------- #
# 22.5/FA-2: internal apprentice tool-budget metering (generation calls)
# --------------------------------------------------------------------------- #
_GREET = "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n"
_GREET_PATCH = {
    "op": "patch",
    "path": "greet.py",
    "old_string": "def greet(name: str) -> str:\n    return f'Hello, {name}!'",
    "new_string": (
        "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n\n\n"
        "def farewell(name: str) -> str:\n    return f'Goodbye, {name}!'"
    ),
}


def _greet_repo(tmp_path: Path) -> Path:
    repo = _git_repo(tmp_path)
    (repo / "greet.py").write_text(_GREET, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "greet"], check=True, capture_output=True
    )
    return repo


def _three_call_stub() -> _StubLLM:
    """Two garbage answers, then a valid patch: success needs a 3rd call."""
    return _StubLLM(["no json phase one", "no json phase two", _edits_json([_GREET_PATCH])])


def test_apprentice_edit_refuses_call_over_tool_budget(tmp_path: Path, monkeypatch) -> None:
    repo = _greet_repo(tmp_path)
    stub = _three_call_stub()
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(
        repo, [], "add farewell", llm=stub, run_review_flag=True, tool_budget=2
    )
    assert report.gate == "FAIL", report.failure_detail
    assert "tool_budget_exceeded" in report.failure_detail
    assert "used=2" in report.failure_detail
    assert "limit=2" in report.failure_detail
    assert report.effective_tool_budget == 2
    assert "tool_budget_used=2" in report.caveats
    assert len(stub.prompts) == 2  # the 3rd generation was refused, never made
    assert report.changed_paths == ()
    assert (repo / "greet.py").read_text(encoding="utf-8") == _GREET  # nothing written


def test_apprentice_edit_under_tool_budget_passes(tmp_path: Path, monkeypatch) -> None:
    repo = _greet_repo(tmp_path)
    stub = _three_call_stub()
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    report = run_apprentice_edit(
        repo, [], "add farewell", llm=stub, run_review_flag=True, tool_budget=3
    )
    assert report.gate == "PASS", report.failure_detail
    assert report.effective_tool_budget == 3
    assert "tool_budget_used=3" in report.caveats
    assert len(stub.prompts) == 3
    assert report.changed_paths == ("greet.py",)


def test_apprentice_scaffold_refuses_call_over_tool_budget(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    stub = _StubLLM(
        [
            _file("VALUE = 41\n"),
            _file("import app\n\ndef test_value():\n    assert app.VALUE == 41\n"),
        ]
    )
    report = run_apprentice(
        repo, ["unused"], "build a minimal module", run_review_flag=False, llm=stub, tool_budget=1
    )
    assert report.gate == "FAIL", report.failure_detail
    assert "tool_budget_exceeded" in report.failure_detail
    assert "used=1" in report.failure_detail
    assert "limit=1" in report.failure_detail
    assert report.effective_tool_budget == 1
    assert len(stub.prompts) == 1  # second planned file's call was refused
    assert not (repo / "app.py").exists()  # coding agent never ran: nothing written


def test_orchestration_threads_tool_budget_into_apprentice_lane(
    tmp_path: Path, monkeypatch
) -> None:
    from agency.forge.orchestration import BlacksmithOps, JobState

    repo = _greet_repo(tmp_path)
    stub = _three_call_stub()
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())

    striker_kwargs: list[dict[str, object]] = []

    def fake_striker(*_args: object, **kwargs: object) -> object:
        striker_kwargs.append(dict(kwargs))
        return _fake_report().model_copy(
            update={
                "gate": "FAIL",
                "exit_code": 1,
                "failure_detail": "striker stub failed",
            }
        )

    ops = BlacksmithOps(tmp_path / "queue.db", runner=fake_striker)
    try:
        job = ops.submit(
            "Code: add farewell",
            "add farewell to greet.py",
            str(repo),
            role="apprentice",
            route="standard",
            scope="docs",
            tool_budget=2,
        )
        outcome = ops.dispatch_next()
        assert outcome is not None and outcome.job_id == job.job_id
        assert outcome.state not in (JobState.AWAITING_HUMAN, JobState.PASSED), (
            outcome.failure_detail
        )
        # Plumbing, not just a unit: effective budget 2 reached the apprentice
        # lane, so its 3rd generation was refused before being made.
        assert len(stub.prompts) == 2
        assert "tool_budget_exceeded" in (outcome.failure_detail or "")
        assert "used=2" in (outcome.failure_detail or "")
        assert "limit=2" in (outcome.failure_detail or "")
        assert (repo / "greet.py").read_text(encoding="utf-8") == _GREET
    finally:
        ops.close()
