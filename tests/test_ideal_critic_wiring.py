"""Wiring proof: risky jobs carry live critic families and fail closed."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from agency.cli.main import app
from agency.forge import external_agent as ea
from agency.forge.critic_providers import CriticUnavailableError
from agency.forge.evidence import EvidenceStore
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps
from tests.test_forge_orchestration import _report


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "init"], check=True, capture_output=True
    )
    return repo


def test_submit_persists_critic_and_spec_fields(tmp_path) -> None:
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *a, **k: _report(),
        evidence=EvidenceStore(str(tmp_path / "e.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "m.db")),
    )
    job = ops.submit(
        "Risky work",
        "do work",
        str(tmp_path),
        route="risky",
        feature="demo",
        critic_families=("claude", "gpt"),
        risky_critics=("APPROVE",),
        risky_gold_file="gold.json",
    )
    assert job.feature == "demo"
    assert job.spec_required is True
    assert job.critic_families == ("claude", "gpt")
    assert job.risky_critics == ("APPROVE",)
    assert job.risky_gold_file == "gold.json"


def test_dispatch_forwards_critic_families_to_worker(tmp_path) -> None:
    seen: list[dict] = []

    def runner(repo, command, order, **kwargs):
        seen.append(kwargs)
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "e.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "m.db")),
    )
    ops.submit(
        "Risky work",
        "do work",
        str(tmp_path),
        route="risky",
        role="striker",
        critic_families=("claude", "gpt"),
        contract_sha256="a" * 64,
    )
    ops.dispatch_next()
    assert seen and seen[0].get("critic_families") == ("claude", "gpt")


def test_cli_submit_accepts_critic_family_and_feature(tmp_path) -> None:
    db = tmp_path / "jobs.db"
    result = CliRunner().invoke(
        app,
        [
            "forge",
            "submit",
            "--title",
            "Risky work",
            "--task",
            "do work",
            "--repo",
            str(tmp_path),
            "--db",
            str(db),
            "--class",
            "risky",
            "--critic-family",
            "claude",
            "--critic-family",
            "gpt",
            "--feature",
            "demo",
        ],
    )
    assert result.exit_code == 0, result.output
    ops = BlacksmithOps(
        str(db),
        runner=lambda *a, **k: _report(),
        evidence=EvidenceStore(str(tmp_path / "e.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "m.db")),
    )
    match = re.search(r"Submitted (\S+)", result.output)
    assert match is not None
    job = ops.get(match.group(1))
    assert job.critic_families == ("claude", "gpt")
    assert job.feature == "demo"


def test_external_agent_fails_closed_without_second_critic(tmp_path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)

    def unavailable(*args, **kwargs):
        raise CriticUnavailableError(detail="only one usable family")

    monkeypatch.setattr(ea, "build_live_critics", unavailable)

    def fake_agent(cmd_list, cwd, timeout_s, *, env=None):
        Path(cwd, "README.md").write_text("changed\n", encoding="utf-8")
        return (0, "", "")

    monkeypatch.setattr(ea, "_run_agent", fake_agent)
    report = ea.run_external_agent(
        str(repo),
        ["fake-agent", "run"],
        "change README",
        route="risky",
        critic_families=("claude", "gpt"),
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert "second_critic_unavailable" in report.caveats


def test_holdout_runs_unseen_and_blocks_on_failure(tmp_path, monkeypatch) -> None:
    repo = _git_repo(tmp_path)
    commands: list[list[str]] = []

    def fake_agent(cmd_list, cwd, timeout_s, *, env=None):
        commands.append(list(cmd_list))
        Path(cwd, "README.md").write_text("changed\n", encoding="utf-8")
        return (0, "", "")

    monkeypatch.setattr(ea, "_run_agent", fake_agent)
    scenario = {
        "name": "hidden-scenario",
        "command": ["python", "-c", "import sys; sys.exit(1)"],
    }
    report = ea.run_external_agent(
        str(repo),
        ["fake-agent", "run", "{task}"],
        "change README",
        route="risky",
        holdout_scenarios=(scenario,),
        run_review_flag=False,
        cleanup=True,
    )
    assert report.gate == "FAIL"
    assert report.holdout_gate == "FAIL"
    assert "holdout_unseen" in report.caveats
    assert commands and "hidden-scenario" not in " ".join(commands[0])


def test_submit_and_dispatch_carry_holdout_scenarios(tmp_path) -> None:
    seen: list[dict] = []

    def runner(repo, command, order, **kwargs):
        seen.append(kwargs)
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "e.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "m.db")),
    )
    scenario = {"name": "hidden", "command": "python -m pytest"}
    job = ops.submit(
        "Risky work",
        "do work",
        str(tmp_path),
        route="risky",
        role="striker",
        holdout_scenarios=(scenario,),
        contract_sha256="a" * 64,
    )
    assert job.holdout_scenarios == (scenario,)
    ops.dispatch_next()
    assert seen and seen[0].get("holdout_scenarios") == (scenario,)
