"""Spec-gated Forge TUI build loop — driven entirely by fake agents/pipelines.

No real coding agent (opencode) is launched in any of these tests.
"""

from __future__ import annotations

import hashlib
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agency.forge.candidate import CandidateArtifact, CandidateRefused
from agency.forge.worker_command import UnsupportedWorkerMode, build_worker_command
from agency.tui.forge_app import BUILD_BRANCH, BuildResult, ForgeApp, build_from_spec

VALID_SPEC = (
    "build a cli tool that sorts lines\n"
    "scope: read stdin and write sorted stdout\n"
    "acceptance: piping unsorted input prints sorted output\n"
    "test_plan: pytest\n"
    "repo: .\n"
)


@dataclass(frozen=True)
class FakeAgentReport:
    gate: str = "PASS"
    changed_paths: tuple[str, ...] = ("new_feature.py",)
    worktree_path: str = ""
    isolation_violations: tuple[str, ...] = ()
    main_repo_changes: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ()
    worker_failure: str = ""
    policy_allowed: bool = True
    worker_log_path: str = ""
    exit_code: int | None = 0


@dataclass(frozen=True)
class FakeGate:
    gate: str = "PASS"


@dataclass(frozen=True)
class FakePipelineReport:
    gate: str = "PASS"
    inspection: FakeGate = field(default_factory=FakeGate)
    security: FakeGate = field(default_factory=FakeGate)
    tests: FakeGate = field(default_factory=FakeGate)


def _fake_agent(calls: list[dict[str, Any]], report: FakeAgentReport) -> Any:
    def runner(repo_root: Any, command: Any, task: str, **kwargs: Any) -> FakeAgentReport:
        calls.append({"repo_root": repo_root, "command": command, "task": task, **kwargs})
        return report

    return runner


def _fake_pipeline(calls: list[dict[str, Any]], report: FakePipelineReport) -> Any:
    def runner(root: Any, changed: Any, **kwargs: Any) -> FakePipelineReport:
        calls.append({"root": root, "changed": changed, **kwargs})
        return report

    return runner


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init"],
        ["config", "user.email", "t@t.com"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "README.md").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    return repo


def _fake_exporter(worktree: Any, output_path: Path) -> CandidateArtifact:
    return CandidateArtifact(
        artifact_id="candidate-fixture",
        base_commit="0" * 40,
        format="git-patch",
        sha256=hashlib.sha256(b"fixture").hexdigest(),
        payload_path=str(output_path),
        size_bytes=7,
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }


@pytest.mark.asyncio
async def test_thin_spec_blocked_and_no_agent_invoked(tmp_path, monkeypatch):
    agent_calls: list[dict[str, Any]] = []
    pipeline_calls: list[dict[str, Any]] = []
    app = ForgeApp(
        repo=str(tmp_path),
        agent_runner=_fake_agent(agent_calls, FakeAgentReport()),
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
    )
    said: list[str] = []
    app.say = said.append

    async def _raise(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("no llm in tests")

    monkeypatch.setattr(app.brain, "ask", _raise)

    async with app.run_test():
        await app.handle_message("fix it")

    assert app.spec_passed is False
    assert agent_calls == []
    assert pipeline_calls == []
    assert not (tmp_path / ".forge-spec.md").exists()
    assert any("Not enough to build" in line for line in said)


@pytest.mark.asyncio
async def test_valid_spec_invokes_fake_agent_and_surfaces_verdict(tmp_path):
    agent_calls: list[dict[str, Any]] = []
    pipeline_calls: list[dict[str, Any]] = []
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    app = ForgeApp(
        repo=str(tmp_path),
        agent_runner=_fake_agent(
            agent_calls,
            FakeAgentReport(
                changed_paths=("feature.py", "tests/test_feature.py"), worktree_path=str(worktree)
            ),
        ),
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
        build_fn=lambda repo, spec, **kw: build_from_spec(
            repo, spec, candidate_exporter=_fake_exporter, **kw
        ),
    )
    said: list[str] = []
    app.say = said.append

    async with app.run_test():
        await app.handle_message(VALID_SPEC)

    assert app.spec_passed is True
    assert len(agent_calls) == 1
    assert agent_calls[0]["repo_root"] == Path(str(tmp_path))
    assert agent_calls[0]["cleanup"] is False
    assert "spec minimum met" in " ".join(said)
    assert any("build gate=PASS" in line for line in said)
    assert any("feature.py, tests/test_feature.py" in line for line in said)


def test_pipeline_runs_with_tests_enabled_on_worktree(tmp_path):
    pipeline_calls: list[dict[str, Any]] = []
    worktree = tmp_path / "wt"
    worktree.mkdir()
    result = build_from_spec(
        tmp_path,
        VALID_SPEC,
        agent_runner=_fake_agent([], FakeAgentReport(worktree_path=str(worktree))),
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
        candidate_exporter=_fake_exporter,
    )

    assert isinstance(result, BuildResult)
    assert result.worker_model == "opencode/nemotron-3.5-lightning-free"
    assert len(pipeline_calls) == 1
    assert pipeline_calls[0]["run_tests_flag"] is True
    assert pipeline_calls[0]["task"] == VALID_SPEC
    assert pipeline_calls[0]["root"] == str(worktree)
    assert pipeline_calls[0]["changed"] == ["new_feature.py"]
    assert result.tests_gate == "PASS"
    assert result.gate == "PASS"


def test_worker_timeout_preserves_worktree_candidate_and_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENCY_FORGE_WORKER_FALLBACKS", "")
    repo = _git_repo(tmp_path)
    worktree = tmp_path / "timeout-worktree"
    worktree.mkdir()
    (worktree / "partial.py").write_text("PARTIAL = True\n", encoding="utf-8")
    pipeline_calls: list[dict[str, Any]] = []
    removed: list[str] = []
    result = build_from_spec(
        repo,
        VALID_SPEC,
        agent_runner=_fake_agent(
            [],
            FakeAgentReport(
                gate="FAIL",
                changed_paths=("partial.py",),
                worktree_path=str(worktree),
                worker_failure="timeout",
                worker_log_path=str(tmp_path / "worker.log"),
            ),
        ),
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
        candidate_exporter=_fake_exporter,
        worktree_remover=lambda _repo, path: removed.append(path),
    )

    assert result.gate == "FAIL"
    assert result.failure_class == "worker_unavailable"
    assert result.worktree_path == str(worktree)
    assert worktree.is_dir()
    assert result.candidate_path
    assert result.attempt_durations_s and result.attempt_durations_s[0] >= 0
    assert len(result.worker_log_paths) == 1
    assert Path(result.worker_log_paths[0]).name == "worker.log"
    assert removed == []
    assert pipeline_calls == []


def test_worker_preflight_failure_consumes_no_attempt(tmp_path):
    calls: list[dict[str, Any]] = []
    result = build_from_spec(
        tmp_path,
        VALID_SPEC,
        agent_runner=_fake_agent(calls, FakeAgentReport()),
        worker_probe=lambda _model: "worker_unavailable: fixture",
    )

    assert result.attempts == 0
    assert result.failure_class == "worker_unavailable"
    assert calls == []


def test_worker_log_is_redacted(tmp_path, monkeypatch):
    from agency.forge.external_agent import _write_worker_log

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = _write_worker_log("fixture", "token=supersecretvalue", "sk-abcdefghijklmnop123456")
    text = Path(path).read_text(encoding="utf-8")
    assert "supersecretvalue" not in text
    assert "sk-abcdefghijklmnop123456" not in text
    assert "[redacted]" in text


def test_original_checkout_never_written_to(tmp_path):
    repo = _git_repo(tmp_path)
    before = _snapshot(repo)
    worktree = tmp_path / "wt"
    worktree.mkdir()

    def fake_agent(repo_root: Any, command: Any, task: str, **kwargs: Any) -> FakeAgentReport:
        (worktree / "new_feature.py").write_text("x = 1\n", encoding="utf-8")
        return FakeAgentReport(changed_paths=("new_feature.py",), worktree_path=str(worktree))

    pipeline_calls: list[dict[str, Any]] = []
    result = build_from_spec(
        repo,
        VALID_SPEC,
        agent_runner=fake_agent,
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
        candidate_exporter=_fake_exporter,
    )

    assert _snapshot(repo) == before
    assert pipeline_calls[0]["root"] == str(worktree)
    assert (worktree / "new_feature.py").exists()
    assert result.gate == "PASS"


def test_agent_skips_review_so_the_llm_runs_once(tmp_path):
    """The verification pipeline runs the LLM review; the agent pass must not too."""
    agent_calls: list[dict[str, Any]] = []
    pipeline_calls: list[dict[str, Any]] = []
    worktree = tmp_path / "wt"
    worktree.mkdir()

    build_from_spec(
        tmp_path,
        VALID_SPEC,
        agent_runner=_fake_agent(agent_calls, FakeAgentReport(worktree_path=str(worktree))),
        pipeline_runner=_fake_pipeline(pipeline_calls, FakePipelineReport()),
        candidate_exporter=_fake_exporter,
    )

    assert agent_calls[0]["run_tests_flag"] is False
    assert agent_calls[0]["run_review_flag"] is False
    assert pipeline_calls[0]["run_tests_flag"] is True


def test_a04_supported_command(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        agent_runner=_fake_agent(calls, FakeAgentReport(worktree_path=str(tmp_path))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda *_: None,
        model="fixture/model",
    )
    assert len(calls) == 1
    command = calls[0]["command"]
    assert command[:2] == ["opencode", "run"]
    assert "--dir" not in command
    assert command[command.index("--model") + 1] == "fixture/model"


def test_a04_unsupported_configuration_never_starts_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No configuration input exists on this route, so the builder failure is injected."""
    agent_calls: list[dict[str, Any]] = []

    def _unsupported(**_: Any) -> Any:
        return build_worker_command(mode="dir")

    monkeypatch.setattr("agency.tui.forge_app.build_worker_command", _unsupported)
    with pytest.raises(UnsupportedWorkerMode, match="unsupported worker mode 'dir'"):
        build_from_spec(
            _git_repo(tmp_path),
            VALID_SPEC,
            agent_runner=_fake_agent(agent_calls, FakeAgentReport(worktree_path=str(tmp_path))),
            pipeline_runner=_fake_pipeline([], FakePipelineReport()),
            worktree_remover=lambda *_: None,
        )
    assert agent_calls == []


def test_a08_agent_timeout_defaults_to_600(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        agent_runner=_fake_agent(calls, FakeAgentReport(worktree_path=str(tmp_path))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda *_: None,
    )
    assert calls[0]["timeout_s"] == 600


def test_a08_agent_timeout_forwarded(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        agent_runner=_fake_agent(calls, FakeAgentReport(worktree_path=str(tmp_path))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda *_: None,
        agent_timeout_s=90,
    )
    assert calls[0]["timeout_s"] == 90


@pytest.mark.parametrize("bad", [0, True, False, 7201])
def test_a08_invalid_agent_timeout_rejected_before_invocation(tmp_path: Path, bad: Any) -> None:
    calls: list[dict[str, Any]] = []
    with pytest.raises(ValueError, match="agent_timeout_s"):
        build_from_spec(
            _git_repo(tmp_path),
            VALID_SPEC,
            agent_runner=_fake_agent(calls, FakeAgentReport(worktree_path=str(tmp_path))),
            pipeline_runner=_fake_pipeline([], FakePipelineReport()),
            worktree_remover=lambda *_: None,
            agent_timeout_s=bad,
        )
    assert calls == []


def test_a08_timeout_shaped_failure_never_becomes_a_success(tmp_path: Path) -> None:
    """A real timeout report is exit 124 / FAIL / no changes; it must stay FAIL."""
    worktree = tmp_path / "wt"
    worktree.mkdir()
    result = build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        agent_runner=_fake_agent(
            [],
            FakeAgentReport(gate="FAIL", changed_paths=(), worktree_path=str(worktree)),
        ),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda *_: None,
        agent_timeout_s=90,
    )
    assert result.agent_gate == "FAIL"
    assert result.changed_paths == ()
    assert result.gate == "FAIL"


def test_a11_build_result_accepts_legacy_payloads() -> None:
    legacy = {
        "gate": "PASS",
        "agent_gate": "PASS",
        "pipeline_gate": "PASS",
        "inspection_gate": "PASS",
        "security_gate": "PASS",
        "tests_gate": None,
        "changed_paths": [],
        "protected_paths": [],
        "isolation_violations": [],
        "worktree_path": "",
        "note": "legacy",
    }
    result = BuildResult.model_validate(legacy)
    assert result.candidate_id == ""
    assert result.candidate_base == ""
    assert result.candidate_sha256 == ""
    assert result.candidate_path == ""


def _git_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """A real repo plus a linked worktree holding one untracked change."""
    repo = _git_repo(tmp_path)
    worktree = tmp_path / "linked-wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "a11-wt", str(worktree)],
        check=True,
        capture_output=True,
    )
    (worktree / "feature.py").write_text("x = 1\n", encoding="utf-8")
    return repo, worktree


def test_a11_export_precedes_removal_and_carries_identity(tmp_path: Path) -> None:
    repo, worktree = _git_worktree(tmp_path)
    candidate_dir = tmp_path / "candidates"
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    at_removal: list[bytes] = []

    def remover(_repo: Any, _worktree: str) -> None:
        patches = list(candidate_dir.glob("*.patch"))
        assert patches, "candidate payload must exist before the worktree is removed"
        at_removal.append(patches[0].read_bytes())

    result = build_from_spec(
        repo,
        VALID_SPEC,
        agent_runner=_fake_agent(
            [], FakeAgentReport(changed_paths=("feature.py",), worktree_path=str(worktree))
        ),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=remover,
        candidate_dir=candidate_dir,
    )

    assert result.gate == "PASS"
    assert result.candidate_id.startswith("candidate-")
    assert result.candidate_base == base
    payload = Path(result.candidate_path).read_bytes()
    assert result.candidate_sha256 == hashlib.sha256(payload).hexdigest()
    assert at_removal == [payload]
    assert b"feature.py" in payload


def test_a11_cleanup_on_pipeline_exception_publishes_nothing(tmp_path: Path) -> None:
    removed: list[str] = []
    exported: list[Any] = []

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("pipeline exploded")

    with pytest.raises(RuntimeError, match="pipeline exploded"):
        build_from_spec(
            tmp_path,
            VALID_SPEC,
            agent_runner=_fake_agent([], FakeAgentReport(worktree_path=str(tmp_path / "wt"))),
            pipeline_runner=boom,
            worktree_remover=lambda _repo, wt: removed.append(wt),
            candidate_exporter=lambda *a: exported.append(a),
        )
    assert removed == [str(tmp_path / "wt")]
    assert exported == []


def test_a11_failed_export_prevents_delivery_but_still_cleans(tmp_path: Path) -> None:
    removed: list[str] = []

    def failing_exporter(*_a: Any) -> Any:
        raise CandidateRefused("payload refused by policy")

    result = build_from_spec(
        tmp_path,
        VALID_SPEC,
        agent_runner=_fake_agent([], FakeAgentReport(worktree_path=str(tmp_path / "wt"))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda _repo, wt: removed.append(wt),
        candidate_exporter=failing_exporter,
    )

    assert result.gate == "FAIL"
    assert result.candidate_id == ""
    assert result.candidate_base == ""
    assert result.candidate_sha256 == ""
    assert result.candidate_path == ""
    assert removed == [str(tmp_path / "wt")]


def test_a11_pipeline_fail_publishes_no_candidate(tmp_path: Path) -> None:
    exported: list[Any] = []
    result = build_from_spec(
        tmp_path,
        VALID_SPEC,
        agent_runner=_fake_agent([], FakeAgentReport(worktree_path=str(tmp_path / "wt"))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport(gate="FAIL")),
        worktree_remover=lambda *_: None,
        candidate_exporter=lambda *a: exported.append(a),
    )

    assert result.gate == "FAIL"
    assert exported == []
    assert result.candidate_id == ""


def test_a11_overlapping_runs_serialize_without_cross_contamination(tmp_path: Path) -> None:
    active = 0
    max_active = 0
    guard = threading.Lock()
    release = threading.Event()
    second_started = threading.Event()
    worktrees: list[Path] = []
    branches: list[Any] = []
    results: list[Any] = [None, None]

    def slow_agent(_repo: Any, _command: Any, _task: str, **kwargs: Any) -> FakeAgentReport:
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
            branches.append(kwargs.get("branch"))
            wt = tmp_path / f"wt-{len(worktrees)}"
            wt.mkdir()
            worktrees.append(wt)
        release.wait(timeout=10)
        with guard:
            active -= 1
        return FakeAgentReport(worktree_path=str(wt))

    def exporter(worktree: Any, output_path: Path) -> CandidateArtifact:
        name = Path(worktree).name
        return CandidateArtifact(
            artifact_id=f"candidate-{name}",
            base_commit="0" * 40,
            format="git-patch",
            sha256=hashlib.sha256(name.encode()).hexdigest(),
            payload_path=str(output_path),
            size_bytes=len(name),
        )

    def run(index: int, started: threading.Event | None = None) -> None:
        if started is not None:
            started.set()
        results[index] = build_from_spec(
            tmp_path,
            VALID_SPEC,
            agent_runner=slow_agent,
            pipeline_runner=_fake_pipeline([], FakePipelineReport()),
            worktree_remover=lambda *_: None,
            candidate_exporter=exporter,
        )

    first = threading.Thread(target=run, args=(0,))
    first.start()
    deadline = time.monotonic() + 5
    while max_active == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    second = threading.Thread(target=run, args=(1, second_started))
    second.start()
    assert second_started.wait(timeout=5)
    time.sleep(0.5)
    observed_while_first_held = max_active
    release.set()
    first.join(timeout=10)
    second.join(timeout=10)

    assert not first.is_alive() and not second.is_alive()
    assert observed_while_first_held == 1
    assert max_active == 1
    assert branches == [BUILD_BRANCH, BUILD_BRANCH]
    assert len(worktrees) == 2
    assert results[0].gate == "PASS" and results[1].gate == "PASS"
    assert results[0].candidate_id != results[1].candidate_id


def test_manifest_reaches_worker(tmp_path):
    calls = []
    build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        expected_files=("site/index.html",),
        agent_runner=_fake_agent(calls, FakeAgentReport(worktree_path=str(tmp_path))),
        pipeline_runner=_fake_pipeline([], FakePipelineReport()),
        worktree_remover=lambda *_: None,
    )
    assert calls[0]["expected_files"] == ("site/index.html",)


@pytest.mark.parametrize("reason", ["expected_files_missing", "files_outside_expected_scope"])
def test_manifest_failure_skips_review_and_cleans_worktree(tmp_path, reason):
    calls = []
    removed = []
    report = FakeAgentReport(gate="FAIL", worktree_path=str(tmp_path / "wt"), caveats=(reason,))
    result = build_from_spec(
        _git_repo(tmp_path),
        VALID_SPEC,
        expected_files=("site/index.html",),
        agent_runner=_fake_agent([], report),
        pipeline_runner=_fake_pipeline(calls, FakePipelineReport()),
        worktree_remover=lambda repo, tree: removed.append(tree),
    )
    assert result.gate == "FAIL" and result.manifest_errors == (reason,)
    assert not calls and not result.candidate_id
    assert removed == [report.worktree_path]
