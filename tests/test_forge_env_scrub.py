"""FGA-5A: external-agent child env is scrubbed; parent env is not mutated."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agency.forge import external_agent as ea
from agency.forge.env_config import parse_env_file, scrubbed_child_env
from agency.forge.external_agent import run_external_agent


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "init"], check=True, capture_output=True
    )
    return repo


def test_parse_env_file_does_not_mutate_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FORGE_SENTINEL_SECRET", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "FORGE_SENTINEL_SECRET=sentinel-value\nOPENAI_API_KEY=provider-key\n",
        encoding="utf-8",
    )
    parsed = parse_env_file(env_file)
    assert parsed == {
        "FORGE_SENTINEL_SECRET": "sentinel-value",
        "OPENAI_API_KEY": "provider-key",
    }
    assert "FORGE_SENTINEL_SECRET" not in os.environ


def test_scrubbed_child_env_denylist_minus_provider_allowlist() -> None:
    base = {
        "PATH": "/bin",
        "OPENAI_API_KEY": "provider-key",
        "ANTHROPIC_API_KEY": "anthropic-key",
        "AGENCY_FORGE_LLM_API_KEY": "forge-key",
        "RELEASE_TOKEN": "release-value",
        "MY_SECRET_VALUE": "secret-value",
        "AWS_SECRET_ACCESS_KEY": "aws-value",
        "GH_TOKEN": "gh-value",
        "GITHUB_PASSWORD": "github-value",
    }
    child = scrubbed_child_env(base)
    assert child["PATH"] == "/bin"
    assert child["OPENAI_API_KEY"] == "provider-key"
    assert child["ANTHROPIC_API_KEY"] == "anthropic-key"
    assert child["AGENCY_FORGE_LLM_API_KEY"] == "forge-key"
    for key in (
        "RELEASE_TOKEN",
        "MY_SECRET_VALUE",
        "AWS_SECRET_ACCESS_KEY",
        "GH_TOKEN",
        "GITHUB_PASSWORD",
    ):
        assert key not in child


def test_external_agent_child_env_scrubs_sentinel_and_restores_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path)
    (repo / ".env").write_text(
        "FORGE_SENTINEL_SECRET=sentinel-value\n"
        "RELEASE_TOKEN=release-value\n"
        "AWS_ACCESS_KEY_ID=aws-key-id\n"
        "OPENAI_API_KEY=child-provider-key\n",
        encoding="utf-8",
    )
    agent = tmp_path / "agent.py"
    agent.write_text(
        'from pathlib import Path\nPath("README.md").write_text("changed\\n")\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AWS_PARENT_TOKEN", "parent-aws-value")
    monkeypatch.delenv("FORGE_SENTINEL_SECRET", raising=False)
    monkeypatch.delenv("RELEASE_TOKEN", raising=False)
    parent_before = dict(os.environ)

    captured: dict[str, str] = {}
    real_spawn = ea._spawn

    def capturing_spawn(cmd_list, cwd, stdout, stderr, env=None):  # type: ignore[no-untyped-def]
        captured.clear()
        captured.update(env or {})
        return real_spawn(cmd_list, cwd, stdout, stderr, env=env)

    monkeypatch.setattr(ea, "_spawn", capturing_spawn)
    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "change readme",
        cleanup=True,
        run_review_flag=False,
    )
    assert report.gate == "PASS"
    assert "FORGE_SENTINEL_SECRET" not in captured
    assert "RELEASE_TOKEN" not in captured
    assert "AWS_ACCESS_KEY_ID" not in captured
    assert "AWS_PARENT_TOKEN" not in captured
    assert "sentinel-value" not in captured.values()
    assert "release-value" not in captured.values()
    # Provider auth the runner CLI itself needs is allowlisted through.
    assert captured.get("OPENAI_API_KEY") == "child-provider-key"
    # Parent env is unchanged after the run (no durable .env load).
    assert dict(os.environ) == parent_before
    assert "FORGE_SENTINEL_SECRET" not in os.environ


# --------------------------------------------------------------------------- #
# X11: a parent-environment credential never reaches the child or a report
# --------------------------------------------------------------------------- #
def test_parent_credential_is_scrubbed_and_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-abcdefghijklmnop123456"
    monkeypatch.setenv("RELEASE_TOKEN", secret)

    child = scrubbed_child_env(dict(os.environ), {})

    assert secret not in str(child)
    assert os.environ["RELEASE_TOKEN"] == secret  # parent untouched
    redacted = ea._redact_secrets(f"worker failed with token {secret}")
    assert secret not in redacted
