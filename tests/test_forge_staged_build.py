import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.forge import external_agent
from agency.tui.forge_app import build_from_spec


@pytest.fixture
def staged_repo(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    repo.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init")
    (repo / "page.py").write_text("title = 'old'\n")
    git("add", "page.py")
    git("-c", "user.name=Tester", "-c", "user.email=test@example.org", "commit", "-m", "base")
    calls = []

    def run(cmd, cwd, timeout_s, **kwargs):
        if "--agent" in cmd:
            calls.append("design")
            plan = json.dumps(
                {"design": "Landing page website: Use a blue heading", "acceptance": "Check title"}
            )
            return 0, json.dumps({"type": "text", "part": {"text": plan}}), ""
        assert "Use a blue heading" in cmd[-1]
        calls.append("build")
        (Path(cwd) / "page.py").write_text("title = 'blue'\n")
        return 0, "", ""

    monkeypatch.setattr(external_agent, "_run_agent", run)
    return repo, calls


def verify(wt, paths, **kwargs):
    assert kwargs["run_tests_flag"]
    assert (Path(wt) / "page.py").read_text() == "title = 'blue'\n"
    ok = SimpleNamespace(gate="PASS")
    return SimpleNamespace(gate="PASS", tests=ok, security=ok, inspection=ok, review=ok)


@pytest.mark.parametrize("stage", ["design", "build", "direct"])
def test_quota_switches_worker_once_and_checks_real_files(staged_repo, monkeypatch, stage):
    repo, _ = staged_repo
    monkeypatch.setenv("AGENCY_FORGE_WORKER_FALLBACKS", "test/one,test/two")
    models = []

    def run(cmd, cwd, timeout_s, **kwargs):
        model = cmd[cmd.index("--model") + 1]
        models.append(model)
        planning = "--agent" in cmd
        if model == "test/one" and planning == (stage == "design"):
            return (
                1,
                json.dumps(
                    {"type": "error", "error": {"type": "provider.free-limit", "status": 429}}
                ),
                "",
            )
        if planning:
            plan = json.dumps({"design": "Landing page website", "acceptance": "Check page.py"})
            return 0, json.dumps({"type": "text", "part": {"text": plan}}), ""
        (Path(cwd) / "page.py").write_text("title = 'blue'\n")
        return 0, "", ""

    monkeypatch.setattr(external_agent, "_run_agent", run)
    result = build_from_spec(
        repo,
        "Build a landing page",
        model="test/one",
        staged=stage != "direct",
        expected_files=("page.py",),
        pipeline_runner=verify,
    )
    assert result.gate == "PASS" and result.candidate_path
    assert result.worker_model == "test/two" and result.failover_reasons == ("quota",)
    assert (
        models
        == {
            "design": ["test/one", "test/two", "test/two"],
            "build": ["test/one", "test/one", "test/two"],
            "direct": ["test/one", "test/two"],
        }[stage]
    )
    assert result.attempts == (1 if stage == "design" else 2)
    assert (repo / "page.py").read_text() == "title = 'old'\n"


def test_resumes_exact_patch(staged_repo):
    repo, calls = staged_repo

    def stop(*args, **kwargs):
        assert kwargs["task"] == "Build a landing page"
        raise InterruptedError

    with pytest.raises(InterruptedError):
        build_from_spec(repo, "Build a landing page", pipeline_runner=stop)
    result = build_from_spec(repo, "Build a landing page", pipeline_runner=verify)
    assert result.stages == ("design", "build", "test", "review")
    assert result.attempts == 2
    assert result.gate == "PASS"
    assert build_from_spec(repo, "Build a landing page", pipeline_runner=stop) == result
    assert calls == ["design", "build"]
    assert (repo / "page.py").read_text() == "title = 'old'\n"


def test_runtime_repair_preserves_only_verified_preview(staged_repo, monkeypatch):
    from agency.forge.product_check import ProductCheck

    repo, calls = staged_repo
    checks = iter(
        [
            ProductCheck("FAIL", "static", "Script failed", repairable=True),
            ProductCheck("PASS", "static", png=b"verified image"),
        ]
    )
    monkeypatch.setattr("agency.forge.staged_build.check_product", lambda *_: next(checks))
    result = build_from_spec(repo, "Build a website", pipeline_runner=verify)
    assert result.gate == result.runtime_gate == "PASS"
    assert result.attempts == 2 and "runtime" in result.stages
    assert Path(result.preview_path).read_bytes() == b"verified image"
    assert build_from_spec(repo, "Build a website", pipeline_runner=verify) == result
    assert calls == ["design", "build", "build"]


def test_missing_review_blocks_export(staged_repo):
    repo, calls = staged_repo

    def reject(*args, **kwargs):
        report = verify(*args, **kwargs)
        report.review = None
        return report

    result = build_from_spec(repo, "Build a website", pipeline_runner=reject)
    assert result.gate == "FAIL" and result.tests_gate == "PASS"
    assert not result.candidate_path
    assert calls == ["design", "build"]


def test_wrong_design_cannot_start_builder(staged_repo, monkeypatch):
    repo, calls = staged_repo

    def wrong(cmd, *args, **kwargs):
        assert "--agent" in cmd
        calls.append("design")
        text = json.dumps({"design": "health endpoint", "acceptance": "check HTTP 200"})
        return 0, json.dumps({"type": "text", "part": {"text": text}}), ""

    monkeypatch.setattr(external_agent, "_run_agent", wrong)
    monkeypatch.setattr("agency.forge.staged_build.time.sleep", lambda _: None)
    for _ in range(2):
        result = build_from_spec(repo, "Build a landing page", expected_files=("page.py",))
        assert result.gate == "FAIL" and not result.stages
    assert calls == ["design"] * 3


@pytest.mark.parametrize("failure", ["test", "review", "persistent", "security", "offline"])
def test_staged_repair_uses_feedback_and_respects_limits(staged_repo, failure):
    repo, calls = staged_repo
    tasks = []

    def build(repo, command, task, **kwargs):
        tasks.append(task)
        return external_agent.run_external_agent(repo, command, task, **kwargs)

    def check(*args, **kwargs):
        gates = verify(*args, **kwargs)
        if len(tasks) > 1 and failure != "persistent":
            return gates
        gates.gate = "FAIL"
        if failure in ("test", "persistent", "security"):
            gates.tests = SimpleNamespace(
                gate="FAIL",
                returncode=1,
                stdout="FAILED test_title.py::test_blue - password=hidden123",
            )
            if failure == "security":
                gates.security = SimpleNamespace(gate="FAIL")
        else:
            rule = "LLM_REVIEW_FAILED" if failure == "offline" else "TITLE"
            finding = SimpleNamespace(
                rule_id=rule, path="page.py", line=1, resolved=False, severity="high"
            )
            gates.review = SimpleNamespace(gate="FAIL", findings=[finding])
        return gates

    result = build_from_spec(repo, "Build a website", agent_runner=build, pipeline_runner=check)
    if failure in ("security", "offline"):
        assert len(tasks) == 1 and result.gate == "FAIL"
    else:
        assert len(tasks) == (3 if failure == "persistent" else 2)
        assert ("TITLE" if failure == "review" else "test_title.py::test_blue") in tasks[1]
        assert "hidden123" not in tasks[1]
        assert result.gate == ("FAIL" if failure == "persistent" else "PASS")
    assert bool(result.candidate_path) == (result.gate == "PASS")
    assert calls.count("design") == 1
    assert (repo / "page.py").read_text() == "title = 'old'\n"


def test_timed_out_verification_reuses_patch(staged_repo):
    repo, calls = staged_repo

    def retry(*args, **kwargs):
        calls.append("verify")
        if calls.count("verify") == 1:
            raise TimeoutError
        return verify(*args, **kwargs)

    result = build_from_spec(repo, "Build a website", pipeline_runner=retry)
    assert result.gate == "PASS" and result.attempts == 2
    assert calls == ["design", "build", "verify", "verify"]
    Path(result.candidate_path).write_text("modified")
    assert build_from_spec(repo, "Build a website", pipeline_runner=retry).gate == "FAIL"


def test_staged_worker_timeout_preserves_partial_candidate(staged_repo, monkeypatch):
    from agency.forge.worktree import create_worktree

    repo, _ = staged_repo
    monkeypatch.setenv("AGENCY_FORGE_WORKER_FALLBACKS", "")
    preserved: list[str] = []

    def build(repo, command, task, **kwargs):
        info = create_worktree(repo, kwargs["branch"], base_ref=kwargs["base_ref"])
        (Path(info.worktree_path) / "page.py").write_text("title = 'partial'\n")
        preserved.append(info.worktree_path)
        return SimpleNamespace(
            worktree_path=info.worktree_path,
            changed_paths=("page.py",),
            isolation_violations=(),
            main_repo_changes=(),
            protected_paths=(),
            policy_allowed=True,
            gate="FAIL",
            worker_failure="timeout",
            worker_log_path=str(Path(info.worktree_path) / "worker.log"),
        )

    result = build_from_spec(
        repo,
        "Build a landing page",
        staged=True,
        agent_runner=build,
        pipeline_runner=verify,
    )

    assert result.gate == "FAIL"
    assert result.failure_class == "worker_unavailable"
    assert result.candidate_path
    assert Path(result.worktree_path).is_dir()
    assert preserved == [result.worktree_path]


def test_native_opencode_preserves_multiline_arguments(tmp_path, monkeypatch):
    shim = tmp_path / "opencode.cmd"
    native = tmp_path / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    monkeypatch.setattr(external_agent.shutil, "which", lambda _: str(shim))
    monkeypatch.setattr(external_agent, "_is_windows", lambda: True)
    assert external_agent._resolve_executable("opencode") == str(shim)
    native.parent.mkdir(parents=True)
    native.touch()
    assert external_agent._resolve_executable("opencode") == str(native)
