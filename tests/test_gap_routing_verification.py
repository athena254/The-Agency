"""Gap-closure tests: explicit routing, verifier binding, fixture overlay, base_commit.

These tests are written first (RED) and drive the minimal implementation for
the routing/verification gap. No live model keys or releases are involved.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agency.autonomy.loop_driver import CriterionResult, candidate_sha256
from agency.autonomy.loop_gates import (
    AcceptanceVerifier,
    ForgeGateRunner,
    NoopVerifier,
    Verdict,
)
from agency.autonomy.loop_state import LoopItem
from agency.cli.main import app
from agency.forge import external_agent as ea
from agency.forge.external_agent import run_external_agent
from agency.forge.orchestration import BlacksmithOps
from agency.forge.routing import resolve_route, route_job


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "a@b.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "seed.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def _item(item_id: str = "a", **over) -> LoopItem:
    args = {"id": item_id, "title": item_id}
    args.update(over)
    return LoopItem(**args)


# --- routing.py: changed_paths inform the class -----------------------------


def test_route_job_escalates_protected_paths() -> None:
    got = route_job("rename", changed_paths=["src/agency/auth/login.py"])
    assert got.job_class == "risky"


def test_route_job_public_api_or_code_is_at_least_standard() -> None:
    assert route_job("public API rename").job_class == "standard"
    assert route_job("rename symbol", changed_paths=["pkg/api.py"]).job_class == "standard"
    assert route_job("formatting", changed_paths=["src/mod.py"]).job_class == "standard"


def test_route_job_docs_only_stays_trivial() -> None:
    got = route_job("rename", changed_paths=["docs/guide.md", "README.md"])
    assert got.job_class == "trivial"


def test_resolve_route_named_classes_are_authoritative() -> None:
    assert (
        resolve_route("trivial", "harden auth permissions", ["src/auth.py"]).job_class == "trivial"
    )
    assert resolve_route("risky", "fix typo").job_class == "risky"
    assert resolve_route("standard", "fix typo").job_class == "standard"


# --- CLI -> queue boundary --------------------------------------------------


@pytest.mark.parametrize("job_class", ["trivial", "risky"])
def test_cli_submit_queues_named_route_model_and_budget(tmp_path: Path, job_class: str) -> None:
    db = tmp_path / f"{job_class}.db"
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "Neutral title",
            "--task",
            "neutral task text",
            "--repo",
            str(tmp_path),
            "--db",
            str(db),
            "--class",
            job_class,
        ],
    )
    assert result.exit_code == 0, result.output
    ops = BlacksmithOps(str(db))
    try:
        job = ops.status().recent[0]
        expected = resolve_route(job_class)
        assert job.route == expected.job_class
        assert job.model == expected.model
        assert job.tool_budget == expected.tool_budget
    finally:
        ops.close()


def test_cli_submit_rejects_invalid_class_before_queueing(tmp_path: Path) -> None:
    db = tmp_path / "bad.db"
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "t",
            "--task",
            "t",
            "--repo",
            str(tmp_path),
            "--db",
            str(db),
            "--class",
            "bogus",
        ],
    )
    assert result.exit_code != 0
    assert "class" in result.output.lower() or "invalid" in result.output.lower()
    ops = BlacksmithOps(str(db))
    try:
        assert ops.status().total == 0
    finally:
        ops.close()


# --- loop_gates.py / loop_driver.py: verifier provenance --------------------


def test_verdict_carries_identity_sha_and_criteria(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    item = _item(acceptance=("test_ok.py",))
    verdict = AcceptanceVerifier(verifier_id="acceptance-v1").verify(repo, item, ["seed.py"])
    assert verdict.verifier_id == "acceptance-v1"
    assert verdict.candidate_sha256 == candidate_sha256(repo, ["seed.py"])
    assert [c.name for c in verdict.criterion_results] == ["test_ok.py"]
    assert all(c.gate == "PASS" for c in verdict.criterion_results)


def test_gate_result_carries_verdict_provenance(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)

    class _NamedVerifier:
        def verify(self, worktree, item, changed_paths):
            return Verdict(
                gate="PASS",
                verifier_id="v1",
                candidate_sha256="abc",
                criterion_results=(CriterionResult(name="criterion-1", gate="PASS"),),
            )

    runner = ForgeGateRunner(
        run_tests=False, run_review=False, run_holdout=False, verifier=_NamedVerifier()
    )
    result = runner.run(repo, _item(), ["seed.py"])
    assert result.verifier_id == "v1"
    assert result.candidate_sha256 == "abc"
    assert result.criterion_results == (CriterionResult(name="criterion-1", gate="PASS"),)


def test_noop_verifier_refused_at_shipping_boundary() -> None:
    with pytest.raises(ValueError, match="NoopVerifier"):
        ForgeGateRunner(verifier=NoopVerifier())
    runner = ForgeGateRunner(verifier=NoopVerifier(), allow_noop_verifier=True)
    assert isinstance(runner.verifier, NoopVerifier)


# --- fixture_root overlay (outside the worker-editable worktree) -----------


def test_fixture_root_overlaid_before_acceptance(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "test_fixture.py").write_text(
        "from pathlib import Path\n"
        "def test_fixture():\n"
        "    assert Path('FIXTURE.txt').read_text().strip() == 'from-outside'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add fixture test"], cwd=repo, check=True)
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "FIXTURE.txt").write_text("from-outside\n", encoding="utf-8")
    item = _item(acceptance=("test_fixture.py",))
    assert AcceptanceVerifier().verify(repo, item, []).gate == "FAIL"
    assert AcceptanceVerifier(fixture_root=fixtures).verify(repo, item, []).gate == "PASS"


def test_fixture_root_overlaid_before_holdout(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "check_gold.py").write_text(
        "from pathlib import Path\n"
        "raise SystemExit(0 if Path('GOLD.txt').read_text().strip() == 'gold' else 1)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add holdout check"], cwd=repo, check=True)
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "GOLD.txt").write_text("gold\n", encoding="utf-8")
    command = f"{shlex.quote(sys.executable)} check_gold.py"
    item = _item(description=f"holdout: gold :: {command}")

    def _runner(fixture_root=None):
        return ForgeGateRunner(
            run_tests=False,
            run_review=False,
            verifier=NoopVerifier(),
            allow_noop_verifier=True,
            fixture_root=fixture_root,
        )

    assert _runner().run(repo, item, ["check_gold.py"]).gate == "FAIL"
    assert _runner(fixtures).run(repo, item, ["check_gold.py"]).gate == "PASS"


# --- loop_driver.py: candidate SHA recompute before commit ------------------


def test_candidate_sha256_is_bounded_and_path_scoped(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    first = candidate_sha256(repo, ["seed.py"])
    assert len(first) == 64
    (repo / "seed.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert candidate_sha256(repo, ["seed.py"]) != first
    assert candidate_sha256(repo, ["../escape.py"]) == candidate_sha256(repo, [])


def test_stale_verdict_sha_refuses_commit(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    store = __import__("agency.autonomy.loop_state", fromlist=["LoopStore"]).LoopStore(":memory:")

    class _Worker:
        name = "scripted"

        def run(self, item, worktree, feedback=""):
            (Path(worktree) / "out.txt").write_text("ok", encoding="utf-8")
            from agency.autonomy.loop_driver import WorkerResult

            return WorkerResult(gate="PASS", changed_paths=("out.txt",))

    class _StaleGate:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, worktree, item, changed_paths):
            self.calls += 1
            from agency.autonomy.loop_driver import GateResult

            return GateResult(gate="PASS", candidate_sha256="0" * 64)

    from agency.autonomy.loop_driver import LoopConfig, LoopDriver

    gate = _StaleGate()
    driver = LoopDriver(
        LoopConfig(
            session_id="stale",
            goal="stale sha",
            repo=str(repo),
            branch="agency-loop-stale",
            max_attempts_per_item=2,
        ),
        store,
        _Worker(),
        gate,
        [_item()],
    )
    result = driver.run()
    assert result.items_done == 0
    assert gate.calls == 2
    assert any(e.event == "candidate_sha_mismatch" for e in driver.state.events)
    store.close()


# --- external_agent.py: base_commit recorded --------------------------------


def test_report_records_base_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _git_repo(tmp_path)
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    def fake(cmd_list, cwd, timeout_s, *, env=None):
        Path(cwd, "README.md").write_text("changed\n", encoding="utf-8")
        return (0, "", "")

    monkeypatch.setattr(ea, "_run_agent", fake)
    report = run_external_agent(
        str(repo), ["python", "agent"], "change readme", run_review_flag=False, cleanup=True
    )
    assert report.base_commit == base
    assert report.model_dump_json().count(base) >= 1
