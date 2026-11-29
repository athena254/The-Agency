"""Phase 2a contract: Forge repository-map config, staging and extractor adapter.

Synthetic data only. No extractor process is spawned and no network is used:
the fake runner materialises a tiny ``graph.json`` inside the supplied scratch
directory so argv/env and byte handling can be asserted without the real pin.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agency.forge.repository_map import MAX_GRAPH_BYTES
from agency.forge.repository_map_adapter import RepositoryMapUnavailable, extract_raw
from agency.forge.repository_map_config import (
    RepositoryMapConfig,
    RepositoryMapConfigError,
    load_config,
)
from agency.forge.repository_map_stage import RepositoryMapStagingError, stage_snapshot

ENABLED = "FORGE_REPO_MAP_ENABLED"
EXECUTABLE = "FORGE_REPO_MAP_EXECUTABLE"
MAX_BYTES_KEY = "FORGE_REPO_MAP_MAX_GRAPH_BYTES"

APPROVED = ("pkg/a.py", "pkg/b.py", ".graphifyignore")
GRAPH_BYTES = b'{"graph": {"schema_version": 1, "graphify_version": "0.9.123"}, "nodes": []}'


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class FakeRunner:
    """Records the exact call and optionally writes a synthetic graph.json."""

    def __init__(
        self,
        payload: bytes | None = GRAPH_BYTES,
        *,
        returncode: int = 0,
        exc: BaseException | None = None,
    ) -> None:
        self.payload = payload
        self.returncode = returncode
        self.exc = exc
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        capture_output: bool,
        text: bool,
        timeout: int,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(
            {
                "argv": list(argv),
                "env": dict(env),
                "capture_output": capture_output,
                "text": text,
                "timeout": timeout,
                "check": check,
            }
        )
        if self.exc is not None:
            raise self.exc
        if self.payload is not None:
            out = Path(argv[argv.index("--out") + 1])
            _write(out / "graphify-out" / "graph.json", self.payload)
        return subprocess.CompletedProcess(argv, self.returncode, "", "")


def _expected_argv(exe: str, snapshot: Path, scratch: Path, max_workers: int = 1) -> list[str]:
    return [
        exe,
        "extract",
        str(snapshot),
        "--code-only",
        "--max-workers",
        str(max_workers),
        "--out",
        str(scratch),
    ]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    files = {
        "pkg/a.py": "def alpha():\n    return 1\n",
        "pkg/b.py": "from pkg.a import alpha\n",
        ".graphifyignore": "blocked/\n",
        "blocked/hidden.py": "def hidden(): return 0\n",
        "SENTINEL.txt": "untracked sentinel\n",
        ".git/config": "[core]\n",
        "src-worktrees/wt/w.py": "value = 1\n",
        "data/owner.txt": "owner data\n",
    }
    for rel, text in files.items():
        _write(root / rel, text.encode("utf-8"))
    return root


@pytest.fixture
def repo_with_symlink(repo: Path) -> tuple[Path, str]:
    """Return the repo and the tracked-style path of a link escaping outside it."""
    outside = repo.parent / "outside"
    _write(outside / "leak.py", b"OUTSIDE_SENTINEL\n")
    link = repo / "linked.py"
    try:
        link.symlink_to(outside / "leak.py")
        return repo, "linked.py"
    except (OSError, NotImplementedError):
        pass
    # Windows without symlink privileges still permits directory junctions.
    junction = repo / "linked"
    try:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("symlink/junction creation is unavailable on this host")
    return repo, "linked/leak.py"


@pytest.fixture
def fake_exe(tmp_path: Path) -> Path:
    exe = tmp_path / "tools" / "graphify.exe"
    _write(exe, b"not a real extractor")
    return exe


@pytest.fixture
def enabled_config(fake_exe: Path) -> RepositoryMapConfig:
    return RepositoryMapConfig(enabled=True, executable=str(fake_exe))


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    snap = tmp_path / "snapshot"
    _write(snap / "pkg" / "a.py", b"def alpha(): pass\n")
    return snap


# ------------------------------------------------------------------ #
# config
# ------------------------------------------------------------------ #


def _stub_which(monkeypatch: pytest.MonkeyPatch, result: str | None) -> list[str]:
    """Replace executable discovery with a deterministic, host-independent result."""
    calls: list[str] = []

    def which(name: str) -> str | None:
        calls.append(name)
        return result

    monkeypatch.setattr(shutil, "which", which)
    return calls


def test_default_config_is_enabled_with_a_resolvable_executable(
    monkeypatch: pytest.MonkeyPatch, fake_exe: Path
) -> None:
    monkeypatch.delenv(ENABLED, raising=False)
    monkeypatch.delenv(EXECUTABLE, raising=False)
    calls = _stub_which(monkeypatch, str(fake_exe))

    for config in (load_config(), load_config({})):
        assert config.enabled is True
        assert config.executable == str(fake_exe)
        assert config.schema_version == 1
        assert config.max_graph_bytes == MAX_GRAPH_BYTES
        assert config.timeout_s == 30
        assert config.max_workers == 1
    assert calls == ["graphify", "graphify"]

    explicit = RepositoryMapConfig(enabled=True, executable=str(fake_exe))
    assert explicit.enabled is True


def test_default_config_fails_closed_without_a_resolvable_executable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENABLED, raising=False)
    monkeypatch.delenv(EXECUTABLE, raising=False)
    _stub_which(monkeypatch, None)

    with pytest.raises(RepositoryMapConfigError):
        load_config()
    with pytest.raises(ValidationError):
        RepositoryMapConfig()


def test_discovered_relative_executable_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENABLED, raising=False)
    monkeypatch.delenv(EXECUTABLE, raising=False)
    _stub_which(monkeypatch, "tools/graphify")

    with pytest.raises(RepositoryMapConfigError):
        load_config()


@pytest.mark.parametrize("raw", ["", "   "])
def test_empty_enabled_value_means_on(
    monkeypatch: pytest.MonkeyPatch, fake_exe: Path, raw: str
) -> None:
    monkeypatch.delenv(EXECUTABLE, raising=False)
    _stub_which(monkeypatch, str(fake_exe))

    assert load_config({ENABLED: raw}).enabled is True


@pytest.mark.parametrize("raw", ["1", "true", "yes", "on", "TRUE", " On "])
def test_truthy_values_enable_with_a_supplied_executable(fake_exe: Path, raw: str) -> None:
    config = load_config({ENABLED: raw, EXECUTABLE: str(fake_exe)})
    assert config.enabled is True
    assert config.executable == str(fake_exe)


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "OFF"])
def test_explicit_falsy_values_disable_the_map(
    monkeypatch: pytest.MonkeyPatch, fake_exe: Path, raw: str
) -> None:
    monkeypatch.delenv(EXECUTABLE, raising=False)
    calls = _stub_which(monkeypatch, str(fake_exe))

    config = load_config({ENABLED: raw})
    assert config.enabled is False
    assert config.executable == ""
    assert calls == []
    assert load_config({ENABLED: raw, EXECUTABLE: str(fake_exe)}).enabled is False


def test_unknown_enabled_value_fails_closed(
    monkeypatch: pytest.MonkeyPatch, fake_exe: Path
) -> None:
    calls = _stub_which(monkeypatch, str(fake_exe))

    assert load_config({ENABLED: "perhaps"}).enabled is False
    assert load_config({ENABLED: "perhaps", EXECUTABLE: str(fake_exe)}).enabled is False
    assert calls == []


def test_enabled_requires_absolute_executable() -> None:
    with pytest.raises(RepositoryMapConfigError, match="absolute"):
        load_config({ENABLED: "1", EXECUTABLE: "graphify.exe"})


def test_enabled_accepts_existing_absolute_executable(fake_exe: Path) -> None:
    config = load_config({ENABLED: "true", EXECUTABLE: str(fake_exe), MAX_BYTES_KEY: "1024"})
    assert config.enabled is True
    assert config.executable == str(fake_exe)
    assert config.max_graph_bytes == 1024
    with pytest.raises(ValidationError):
        config.enabled = False  # type: ignore[misc]


def test_enabled_rejects_missing_executable_without_echoing_path(tmp_path: Path) -> None:
    missing = tmp_path / "not-installed" / "graphify.exe"
    with pytest.raises(RepositoryMapConfigError) as exc:
        load_config({ENABLED: "1", EXECUTABLE: str(missing)})
    assert str(missing) not in str(exc.value)
    assert "graphify.exe" not in str(exc.value)


# ------------------------------------------------------------------ #
# staging
# ------------------------------------------------------------------ #


def test_stage_copies_only_approved_tracked_files(repo: Path, tmp_path: Path) -> None:
    dest = tmp_path / "stage-approved"
    tracked = [
        *APPROVED,
        ".git/config",
        "src-worktrees/wt/w.py",
        "data/owner.txt",
    ]
    digest = stage_snapshot(repo, dest, tracked)

    copied = sorted(
        str(path.relative_to(dest)).replace("\\", "/") for path in dest.rglob("*") if path.is_file()
    )
    assert copied == sorted(APPROVED)
    for absent in ("SENTINEL.txt", "blocked/hidden.py", ".git", "src-worktrees", "data"):
        assert not (dest / absent).exists()
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)


def test_stage_rejects_reused_nonempty_destination(repo: Path, tmp_path: Path) -> None:
    dest = tmp_path / "stage-reused"
    dest.mkdir()
    stale = dest / "stale.txt"
    stale.write_bytes(b"stale sentinel\n")

    with pytest.raises(RepositoryMapStagingError, match="destination must be empty"):
        stage_snapshot(repo, dest, APPROVED)

    assert stale.read_bytes() == b"stale sentinel\n"
    assert [path.name for path in dest.iterdir()] == ["stale.txt"]


@pytest.mark.parametrize(
    "bad_path",
    ["../escape.py", "pkg/../../escape.py", "/etc/passwd", "C:\\Windows\\secret.py"],
)
def test_stage_rejects_traversal_and_absolute_entries(
    repo: Path, tmp_path: Path, bad_path: str
) -> None:
    with pytest.raises(RepositoryMapStagingError, match="path"):
        stage_snapshot(repo, tmp_path / "stage-bad", [bad_path])


def test_stage_skips_symlink_entries(repo_with_symlink: tuple[Path, str], tmp_path: Path) -> None:
    repo, linked_path = repo_with_symlink
    dest = tmp_path / "stage-symlink"
    stage_snapshot(repo, dest, [*APPROVED, linked_path])
    assert not (dest / "linked.py").exists()
    assert not (dest / "linked").exists()
    assert not any("leak" in path.name for path in dest.rglob("*"))


def test_stage_enforces_file_cap(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(RepositoryMapStagingError, match="file cap"):
        stage_snapshot(repo, tmp_path / "stage-file-cap", APPROVED, max_files=2)


def test_stage_enforces_byte_cap(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(RepositoryMapStagingError, match="byte cap"):
        stage_snapshot(repo, tmp_path / "stage-byte-cap", APPROVED, max_bytes=8)


def test_stage_digest_is_deterministic_and_content_sensitive(repo: Path, tmp_path: Path) -> None:
    first = stage_snapshot(repo, tmp_path / "stage-one", APPROVED)
    second = stage_snapshot(repo, tmp_path / "stage-two", list(reversed(APPROVED)))
    assert first == second

    _write(repo / "pkg" / "a.py", b"def alpha(): return 2\n")
    third = stage_snapshot(repo, tmp_path / "stage-three", APPROVED)
    assert third != first


# ------------------------------------------------------------------ #
# adapter
# ------------------------------------------------------------------ #


def test_disabled_config_never_calls_runner(snapshot: Path, tmp_path: Path) -> None:
    disabled = RepositoryMapConfig(enabled=False)
    scratch = tmp_path / "scratch-disabled"
    runner = FakeRunner()
    with pytest.raises(RepositoryMapUnavailable, match="disabled"):
        extract_raw(disabled, snapshot, scratch, runner=runner)
    assert runner.calls == []
    assert not scratch.exists()

    # The default runner (real subprocess) must not be reached either.
    with pytest.raises(RepositoryMapUnavailable, match="disabled"):
        extract_raw(disabled, snapshot, tmp_path / "scratch-disabled-2")


def test_enabled_calls_runner_with_fixed_argv_and_scrubbed_env(
    monkeypatch: pytest.MonkeyPatch,
    enabled_config: RepositoryMapConfig,
    snapshot: Path,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret-value")
    monkeypatch.setenv("GH_TOKEN", "token-secret-value")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret-value")
    monkeypatch.setenv("PG_PASSWORD", "database-secret-value")
    monkeypatch.setenv("PYTHONPATH", "C:\\untrusted\\modules")
    monkeypatch.setenv("GRAPHIFY_BACKEND", "llm")
    monkeypatch.setenv("GRAPHIFY_VIZ_NODE_LIMIT", "999")

    scratch = tmp_path / "scratch-good"
    runner = FakeRunner()
    raw = extract_raw(enabled_config, snapshot, scratch, runner=runner)

    assert raw == GRAPH_BYTES
    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["argv"] == _expected_argv(enabled_config.executable, snapshot, scratch)
    assert "--backend" not in call["argv"]
    assert "--exclude" not in call["argv"]

    env = call["env"]
    assert env["GRAPHIFY_BACKEND"] == "none"
    assert env["GRAPHIFY_VIZ_NODE_LIMIT"] == "0"
    assert env["GRAPHIFY_MAX_GRAPH_BYTES"] == str(MAX_GRAPH_BYTES)
    assert env["HOME"] == str(scratch / "home")
    assert env["USERPROFILE"] == str(scratch / "home")
    assert env["TEMP"] == str(scratch / "tmp")
    assert env["TMP"] == str(scratch / "tmp")
    assert env["TMPDIR"] == str(scratch / "tmp")
    assert env["XDG_CACHE_HOME"] == str(scratch / "cache")
    assert "OPENAI_API_KEY" not in env
    assert "GH_TOKEN" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert not any("PASSWORD" in key.upper() for key in env)
    assert "PYTHONPATH" not in env
    assert not any(
        key.upper().startswith("GRAPHIFY_")
        for key in env
        if key
        not in {
            "GRAPHIFY_BACKEND",
            "GRAPHIFY_VIZ_NODE_LIMIT",
            "GRAPHIFY_MAX_GRAPH_BYTES",
        }
    )

    assert call["capture_output"] is True
    assert call["text"] is True
    assert call["timeout"] == 30
    assert call["check"] is False
    assert not scratch.exists()


def test_rejects_reused_nonempty_scratch_without_spawning(
    enabled_config: RepositoryMapConfig, snapshot: Path, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch-reused"
    scratch.mkdir()
    stale = scratch / "stale.txt"
    stale.write_bytes(b"keep me\n")
    runner = FakeRunner()

    with pytest.raises(RepositoryMapUnavailable, match="scratch"):
        extract_raw(enabled_config, snapshot, scratch, runner=runner)

    assert runner.calls == []
    assert stale.read_bytes() == b"keep me\n"


def test_oversized_output_rejected(fake_exe: Path, snapshot: Path, tmp_path: Path) -> None:
    config = RepositoryMapConfig(enabled=True, executable=str(fake_exe), max_graph_bytes=16)
    scratch = tmp_path / "scratch-oversized"
    with pytest.raises(RepositoryMapUnavailable, match="size cap"):
        extract_raw(config, snapshot, scratch, runner=FakeRunner())
    assert not scratch.exists()


def test_missing_graph_json_rejected(
    enabled_config: RepositoryMapConfig, snapshot: Path, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch-missing"
    with pytest.raises(RepositoryMapUnavailable, match="output"):
        extract_raw(enabled_config, snapshot, scratch, runner=FakeRunner(payload=None))
    assert not scratch.exists()


def test_failure_message_hides_paths_argv_and_provider_values(
    monkeypatch: pytest.MonkeyPatch,
    enabled_config: RepositoryMapConfig,
    snapshot: Path,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-super-secret-value")
    scratch = tmp_path / "scratch-secret"
    with pytest.raises(RepositoryMapUnavailable) as exc:
        extract_raw(enabled_config, snapshot, scratch, runner=FakeRunner(returncode=2))
    message = str(exc.value)
    assert "sk-super-secret-value" not in message
    assert str(snapshot) not in message
    assert enabled_config.executable not in message
    assert str(scratch) not in message
    assert "--out" not in message
    assert "--code-only" not in message
    assert not scratch.exists()


def test_timeout_is_reported_as_unavailable(
    enabled_config: RepositoryMapConfig, snapshot: Path, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch-timeout"
    timeout = subprocess.TimeoutExpired(cmd=["graphify", "extract"], timeout=30)
    with pytest.raises(RepositoryMapUnavailable, match="unavailable"):
        extract_raw(enabled_config, snapshot, scratch, runner=FakeRunner(exc=timeout))
    assert not scratch.exists()
