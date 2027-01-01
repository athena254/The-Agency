"""Forge completeness: entry point, report persistence, timeout and protection."""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

from agency.forge import cli as forge_cli
from agency.forge.mcp_server import ForgeMcpServer
from agency.forge.pipeline import ForgePipelineStore, run_pipeline
from tests.test_forge_external_agent import _git_repo, _write_agent


def test_forge_cli_delegates_mcp_subcommand(monkeypatch) -> None:
    seen: list[list[str]] = []

    class FakeApp:
        def __call__(self, args: list[str]) -> None:
            seen.append(args)

    import importlib

    agency_main = importlib.import_module("agency.cli.main")

    monkeypatch.setattr(agency_main, "app", FakeApp())
    monkeypatch.setattr(sys, "argv", ["forge", "mcp", "--transport", "stdio"])

    forge_cli.main()

    assert seen == [["forge", "mcp", "--transport", "stdio"]]


def test_pipeline_persists_report_when_store_given(tmp_path: Path) -> None:
    db = tmp_path / "pipeline.db"
    store = ForgePipelineStore(str(db))
    try:
        report = run_pipeline(
            tmp_path, ["README.md"], run_tests_flag=False, run_review_flag=False, store=store
        )
        assert store.load(report.report_id) is not None
    finally:
        store.close()


def test_mcp_pipeline_persists_report_with_db(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("hi\n")
    db = str(tmp_path / "reports.db")
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "forge_pipeline",
            "arguments": {
                "root": str(tmp_path),
                "changed_paths": ["README.md"],
                "run_review": False,
                "db": db,
            },
        },
    }
    response = asyncio.run(ForgeMcpServer().handle(payload))
    assert response is not None
    body = response["result"]["structuredContent"]
    assert body["ok"] is True
    store = ForgePipelineStore(db)
    try:
        assert len(store.list_reports()) == 1
    finally:
        store.close()


def test_external_agent_explicit_protected_paths_cover_nested_secrets(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "echo")
    monkeypatch.setenv("AGENCY_FORGE_REVIEW_PROVIDER", "agency")
    monkeypatch.setenv("AGENCY_FORGE_REVIEW_API_KEYS", "")
    repo = _git_repo(tmp_path)
    agent = _write_agent(
        tmp_path,
        "from pathlib import Path\n"
        "p = Path('secrets') / 'api.key'\n"
        "p.parent.mkdir(exist_ok=True)\n"
        "p.write_text('k')\n",
    )
    from agency.forge.external_agent import run_external_agent

    report = run_external_agent(
        str(repo),
        [sys.executable, str(agent)],
        "touch secrets",
        cleanup=True,
        protected_paths=("secrets/api.key",),
    )

    assert report.gate == "FAIL"
    assert "secrets/api.key" in report.protected_paths
    assert "protected_file_modified" in report.caveats


def test_mcp_pipeline_timeout_is_explicit(tmp_path: Path, monkeypatch) -> None:
    import agency.forge.pipeline as pipeline_module

    def slow(*_args: object, **_kwargs: object) -> object:
        import time

        time.sleep(5)
        raise AssertionError("should not complete")

    (tmp_path / "README.md").write_text("pipeline timeout fixture", encoding="utf-8")
    monkeypatch.setattr(pipeline_module, "run_pipeline", slow)
    payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "forge_pipeline",
            "arguments": {
                "root": str(tmp_path),
                "changed_paths": ["README.md"],
                "run_review": False,
                "timeout_s": 1,
            },
        },
    }
    response = asyncio.run(ForgeMcpServer().handle(payload))
    assert response is not None
    body = response["result"]["structuredContent"]
    assert body["ok"] is False
    assert "pipeline_timeout" in body["caveats"]


class _RecordingStream:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def reconfigure(self, *, encoding: str, errors: str) -> None:
        self.calls.append((encoding, errors))


class _RaisingStream:
    def reconfigure(self, *, encoding: str, errors: str) -> None:
        raise OSError("reconfigure unsupported")


def test_ensure_utf8_console_reconfigures_stdout_and_stderr(monkeypatch) -> None:
    stdout = _RecordingStream()
    stderr = _RecordingStream()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)

    forge_cli._ensure_utf8_console()

    assert stdout.calls == [("utf-8", "replace")]
    assert stderr.calls == [("utf-8", "replace")]


def test_ensure_utf8_console_noops_without_reconfigure(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", object())

    forge_cli._ensure_utf8_console()  # must not raise


def test_ensure_utf8_console_swallows_reconfigure_errors(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", _RaisingStream())
    monkeypatch.setattr(sys, "stderr", _RaisingStream())

    forge_cli._ensure_utf8_console()  # must not raise


def test_ensure_utf8_console_continues_past_failing_stream(monkeypatch) -> None:
    stderr = _RecordingStream()
    monkeypatch.setattr(sys, "stdout", _RaisingStream())
    monkeypatch.setattr(sys, "stderr", stderr)

    forge_cli._ensure_utf8_console()  # must not raise

    assert stderr.calls == [("utf-8", "replace")]


def test_forge_cli_main_ensures_utf8_console(monkeypatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(forge_cli, "_ensure_utf8_console", lambda: calls.append(True), raising=True)
    monkeypatch.setattr(sys, "argv", ["forge", "--help"])

    forge_cli.main()

    assert calls == [True]
