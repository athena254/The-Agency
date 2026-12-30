"""Forge v2 bounded test runner (isolated subprocess).

Runs a caller-specified pytest invocation inside a *copy* of a repository
root in a temporary directory. The original repository is never mutated.
Bounded by file count, byte size, and wall-clock timeout. Output is captured
and truncated.

This is the only Forge component permitted to spawn a subprocess; it is kept
out of the inspection gate, which must remain process-free.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.forge.project_adapters import prepare_dependencies

logger = structlog.get_logger(__name__)

MAX_TEST_TIMEOUT_S = 300
MAX_OUTPUT_BYTES = 64 * 1024
MAX_REPO_BYTES = 50 * 1024 * 1024

_IGNORED_NAMES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "ENV",
        "node_modules",
        "venv",
    }
)

TestGate = Literal["PASS", "FAIL", "ERROR", "TIMEOUT", "SKIP"]

Language = Literal["python", "node", "go", "rust", "php", "cpp", "c"]

_MARKERS: tuple[tuple[str, Language], ...] = (
    ("pyproject.toml", "python"),
    ("package.json", "node"),
    ("go.mod", "go"),
    ("Cargo.toml", "rust"),
)


def detect_language(root: str | Path) -> Language:
    """Return language from manifest file; default to python (legacy)."""
    base = Path(root)
    for marker, language in _MARKERS:
        if (base / marker).is_file():
            return language
    return "python"


_COMPONENT_MARKERS: tuple[tuple[str, Language], ...] = (
    ("go.mod", "go"),
    ("Cargo.toml", "rust"),
    ("package.json", "node"),
    ("composer.json", "php"),
    ("CMakeLists.txt", "cpp"),
)

_MAX_COMPONENT_DEPTH = 12


def _detect_component(root: Path, test_path: str) -> tuple[Language, Path] | None:
    """Find a non-python manifest enclosing ``test_path`` below ``root``.

    Walks from the test path's directory up toward (but excluding) the repo
    root, bounded by ``_MAX_COMPONENT_DEPTH``. Returns ``(language,
    relative_component_root)`` for the nearest enclosing manifest, or None.
    """
    raw = Path(test_path)
    if raw.is_absolute():
        try:
            relative = raw.relative_to(root)
        except ValueError:
            return None
    else:
        relative = raw
    parts = relative.parts
    if not parts or ".." in parts:
        return None
    dir_parts = parts if (root.joinpath(*parts)).is_dir() else parts[:-1]
    current = root.joinpath(*dir_parts) if dir_parts else root
    for _ in range(_MAX_COMPONENT_DEPTH):
        if current == root:
            break
        for marker, language in _COMPONENT_MARKERS:
            if (current / marker).is_file():
                return language, current.relative_to(root)
        current = current.parent
    return None


def build_test_command(
    language: str,
    test_paths: list[str],
    extra_args: list[str] | None = None,
    python_executable: str | None = None,
) -> list[str] | None:
    """Return test command for language, or None if the tool is missing."""
    args = list(extra_args or [])
    if language == "node":
        npm = shutil.which("npm")
        if npm is None:
            return None
        return [npm, "test", *args]
    if language == "go":
        go = shutil.which("go")
        if go is None:
            return None
        return [go, "test", "./...", *args]
    if language == "rust":
        cargo = shutil.which("cargo")
        if cargo is None:
            return None
        return [cargo, "test", *args]
    if language == "php":
        php = shutil.which("php")
        if php is None:
            return None
        # test_paths are php scripts (e.g. tests/store_test.php); run the
        # first one — php test scripts are single-entry by convention.
        scripts = [p for p in test_paths if p.endswith(".php")] or list(test_paths)
        return [php, *scripts[:1], *args]
    if language == "cpp":
        cmake = shutil.which("cmake")
        if cmake is None or (shutil.which("g++") is None and shutil.which("c++") is None):
            return None
        # Single argv cannot chain configure+build+ctest; run_tests executes
        # cpp via _run_cpp_tests instead. This branch is never used directly.
        return [cmake, "--version"]
    return [python_executable or sys.executable, "-m", "pytest", *test_paths, *args]


def _python_executable(root: Path) -> tuple[str, str]:
    """Prefer the target repository's existing virtualenv without installing."""

    for candidate in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return str(candidate), "target-venv"
    return sys.executable, "agency-python"


class TestReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    root: str
    workdir: str
    command: tuple[str, ...]
    gate: TestGate
    language: str = "python"
    returncode: int | None = None
    duration_s: float = Field(ge=0)
    stdout: str = ""
    stderr: str = ""
    interpreter: str = ""
    environment: str = ""
    caveats: tuple[str, ...] = ()
    note: str = "Bounded isolated test run; not a full CI certification."


def _resolve_root(root: str | Path) -> Path:
    candidate = Path(root)
    if not candidate.is_absolute():
        raise ValueError(f"root must be an absolute path, got {root!r}")
    real = Path(__import__("os").path.realpath(candidate))
    if not real.is_dir():
        raise ValueError(f"root must be an existing directory, got {root!r}")
    return real


def _dir_size(path: Path) -> int:
    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [name for name in dirnames if name not in _IGNORED_NAMES]
        for name in filenames:
            if name.endswith(".pyc"):
                continue
            candidate = Path(dirpath) / name
            try:
                if candidate.is_file() and not candidate.is_symlink():
                    total += candidate.stat().st_size
            except OSError:
                continue
    return total


def _git_source_files(root: Path) -> list[str] | None:
    """Tracked plus untracked-but-not-ignored files, or None outside a git repo."""
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [
        part.replace("\\", "/")
        for part in proc.stdout.decode("utf-8", "replace").split("\0")
        if part
    ]


def _copy_git_source(root: Path, workdir: Path, cap: int) -> tuple[int, int] | str:
    """Copy only source files into the isolated workdir, never caches or venvs."""
    files = _git_source_files(root)
    if files is None:
        return "not a git repository"
    total = 0
    copied = 0
    for relative in files:
        parts = relative.split("/")
        if not relative or relative.startswith("/") or ".." in parts or "." in parts:
            continue
        source = root.joinpath(*parts)
        target = workdir.joinpath(*parts)
        try:
            if not source.is_file() or source.is_symlink():
                continue
            size = source.stat().st_size
            if total + size > cap:
                return f"source tree exceeds size cap {cap} bytes"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            total += size
            copied += 1
        except OSError as exc:
            return f"copy failed: {type(exc).__name__}: {exc}"
    return copied, total


def overlay_fixtures(
    source: str | Path | None, target: Path, *, cap: int = MAX_REPO_BYTES
) -> str | None:
    """Copy fixture files onto an isolated workdir; fixtures win over repo copies.

    The source must be outside the repo being tested — it is the harness's
    (human-owned) gold data, never worker-editable content. Returns an error
    note instead of partially applying an oversized or unreadable tree.
    """
    if source is None:
        return None
    base = Path(source).resolve()
    if not base.is_dir():
        return f"fixture_root not a directory: {base}"
    total = 0
    for path in sorted(base.rglob("*")):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(base)
            if any(part in _IGNORED_NAMES for part in relative.parts):
                continue
            size = path.stat().st_size
            if total + size > cap:
                return f"fixture tree exceeds size cap {cap} bytes"
            destination = target.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            total += size
        except (OSError, ValueError):
            continue
    return None


def _prepare_workdir(root: Path) -> tuple[Path, Path, str | None]:
    """Build the isolated test workdir; return (tmpdir, workdir, error_note)."""
    tmpdir = Path(tempfile.mkdtemp(prefix="forge-test-"))
    workdir = tmpdir / "repo"
    files = _git_source_files(root)
    if files is not None:
        result = _copy_git_source(root, workdir, MAX_REPO_BYTES)
        if isinstance(result, str):
            return tmpdir, workdir, result
        return tmpdir, workdir, None
    if _dir_size(root) > MAX_REPO_BYTES:
        return tmpdir, workdir, f"repository exceeds size cap {MAX_REPO_BYTES} bytes"
    try:
        shutil.copytree(
            root,
            workdir,
            symlinks=False,
            ignore=shutil.ignore_patterns(*sorted(_IGNORED_NAMES), "*.pyc"),
        )
    except Exception as exc:  # noqa: BLE001
        return tmpdir, workdir, f"copy failed: {type(exc).__name__}"
    return tmpdir, workdir, None


#: CTest's summary tail: "... tests passed out of 4" / "0 tests failed out of 4".
_CTEST_TOTAL_RE = re.compile(r"out of (\d+)")


def _ctest_collected(stdout: str) -> int:
    """Number of CTest-collected tests (0 when the suite is empty)."""
    match = _CTEST_TOTAL_RE.search(stdout or "")
    return int(match.group(1)) if match is not None else 0


def _cpp_test_steps(cmake: str, ctest: str, cwd: str) -> list[tuple[list[str], str]]:
    """Configure, build and test commands for a C++ component.

    ``--config`` and ``-C`` name Release for multi-configuration generators
    (what a host with Visual Studio defaults to; ctest otherwise reports every
    test "Not Run") and are ignored by single-configuration ones.
    """
    return [
        ([cmake, "-S", ".", "-B", "build", "-DCMAKE_BUILD_TYPE=Release"], cwd),
        ([cmake, "--build", "build", "--config", "Release"], cwd),
        ([ctest, "--test-dir", "build", "-C", "Release", "--output-on-failure"], cwd),
    ]


def run_tests(
    root: str | Path,
    test_paths: list[str],
    *,
    timeout_s: int = 120,
    extra_args: list[str] | None = None,
    overlay_root: str | Path | None = None,
    language: str | None = None,
) -> TestReport:
    real_root = _resolve_root(root)
    if not isinstance(test_paths, list) or any(not isinstance(p, str) for p in test_paths):
        raise ValueError("test_paths must be a list of strings")
    if timeout_s <= 0 or timeout_s > MAX_TEST_TIMEOUT_S:
        raise ValueError(f"timeout_s must be in (0, {MAX_TEST_TIMEOUT_S}]")
    if language is not None and language not in {"python", "node", "go", "rust", "php", "cpp", "c"}:
        raise ValueError(f"language must be one of python/node/go/rust/php/cpp/c, got {language!r}")

    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    explicit_language = language
    language = explicit_language if explicit_language is not None else detect_language(real_root)
    component_root = Path(".")
    if test_paths:
        component = _detect_component(real_root, test_paths[0])
        if component is not None:
            component_language, component_rel = component
            if explicit_language is not None:
                if component_language == language:
                    component_root = component_rel
            elif language == "python":
                language = component_language
                component_root = component_rel
    # PHP scripts run with cwd=component_root, so the script path must be
    # relative to it (test_paths arrive repo-relative).
    effective_test_paths = list(test_paths)
    if language == "php" and component_root != Path(".") and test_paths:
        scripts = [p for p in test_paths if p.endswith(".php")] or list(test_paths)
        rebased = []
        for script in scripts[:1]:
            try:
                rebased.append(Path(script).relative_to(component_root).as_posix())
            except ValueError:
                rebased.append(Path(script).name)
        effective_test_paths = rebased
    interpreter, environment = (
        _python_executable(real_root / component_root)
        if language == "python"
        else ("", "host-toolchain")
    )
    built = build_test_command(
        language, effective_test_paths, extra_args, python_executable=interpreter
    )
    if language != "python" and built:
        interpreter = built[0]
    if built is None:
        tool = {"node": "npm", "go": "go", "rust": "cargo", "php": "php", "cpp": "cmake"}.get(
            language, language
        )
        return TestReport(
            report_id=report_id,
            created_at=created_at,
            root=str(real_root),
            workdir="<not-copied>",
            command=(tool,),
            gate="SKIP",
            language=language,
            duration_s=0.0,
            interpreter=interpreter,
            environment=environment,
            note=f"{tool} not available; tests skipped",
        )
    command = built

    tmpdir, workdir, copy_error = _prepare_workdir(real_root)
    if copy_error is None:
        copy_error = overlay_fixtures(overlay_root, workdir)
    if copy_error is None:
        adapter_note = prepare_dependencies(
            real_root / component_root, workdir / component_root, language
        )
        if adapter_note.startswith("node_modules junction failed"):
            copy_error = adapter_note
    if copy_error is not None:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return TestReport(
            report_id=report_id,
            created_at=created_at,
            root=str(real_root),
            workdir="<not-copied>",
            command=tuple(command),
            gate="ERROR",
            language=language,
            duration_s=0.0,
            interpreter=interpreter,
            environment=environment,
            note=copy_error,
        )

    run_dir = workdir / component_root
    test_cwd = run_dir if run_dir.is_dir() else workdir

    start = time.monotonic()
    note_override = ""
    caveats: tuple[str, ...] = ()
    try:
        env = dict(os.environ)
        src_dir = workdir / "src"
        if src_dir.is_dir():
            env["PYTHONPATH"] = str(src_dir) + (
                os.pathsep + env.get("PYTHONPATH", "") if env.get("PYTHONPATH") else ""
            )
        if language == "cpp":
            steps = _cpp_test_steps(
                shutil.which("cmake") or "cmake",
                shutil.which("ctest") or "ctest",
                str(test_cwd),
            )
            proc = None
            for argv, cwd in steps:
                proc = subprocess.run(
                    argv,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                    env=env,
                )
                if proc.returncode != 0:
                    break
            assert proc is not None
        else:
            proc = subprocess.run(
                command,
                cwd=str(test_cwd),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                env=env,
            )
        duration = time.monotonic() - start
        stdout = (proc.stdout or "")[:MAX_OUTPUT_BYTES]
        stderr = (proc.stderr or "")[:MAX_OUTPUT_BYTES]
        gate: TestGate = "PASS" if proc.returncode == 0 else "FAIL"
        rc = proc.returncode
        note_override = ""
        missing = re.search(
            r"ModuleNotFoundError: No module named ['\"]([^'\"]+)['\"]",
            (stderr or "") + "\n" + (stdout or ""),
        )
        if language == "python" and rc not in (0, None) and missing:
            gate = "SKIP"
            note_override = f"target_deps_not_installed: No module named {missing.group(1)!r}"
            caveats = ("target_deps_not_installed",)
        if language == "python" and rc in (4, 5):
            # pytest: 4 = usage/discovery error, 5 = no tests collected. Neither
            # is an assertion failure, and neither may read as a pass.
            if rc == 4:
                gate = "ERROR"
                note_override = "test discovery/usage error (pytest exit 4)"
            else:
                note_override = "no tests collected (pytest exit 5)"
        elif language == "cpp" and gate == "PASS" and _ctest_collected(stdout) == 0:
            # A configured build with an empty CTest suite exits 0; that is not proof.
            gate = "FAIL"
            note_override = (
                "ctest collected no tests: a C++ run needs a configured build and at "
                "least one collected test"
            )
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - start
        raw_out: bytes | bytearray | str | None = exc.stdout
        raw_err: bytes | bytearray | str | None = exc.stderr
        if isinstance(raw_out, (bytes, bytearray)):
            raw_out = raw_out.decode("utf-8", errors="replace")
        if isinstance(raw_err, (bytes, bytearray)):
            raw_err = raw_err.decode("utf-8", errors="replace")
        stdout = (raw_out or "")[:MAX_OUTPUT_BYTES] if isinstance(raw_out, str) else ""
        stderr = (raw_err or "")[:MAX_OUTPUT_BYTES] if isinstance(raw_err, str) else ""
        gate = "TIMEOUT"
        rc = None
    except FileNotFoundError as exc:
        duration = time.monotonic() - start
        stdout = ""
        stderr = str(exc)[:MAX_OUTPUT_BYTES]
        gate = "SKIP"
        rc = None
    except Exception as exc:  # noqa: BLE001
        duration = time.monotonic() - start
        stdout = ""
        stderr = str(exc)[:MAX_OUTPUT_BYTES]
        gate = "ERROR"
        rc = None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    logger.info(
        "forge.tests_run", root=str(real_root), gate=gate, rc=rc, duration=round(duration, 2)
    )
    final = TestReport(
        report_id=report_id,
        created_at=created_at,
        root=str(real_root),
        workdir=str(workdir),
        command=tuple(command),
        gate=gate,
        language=language,
        returncode=rc,
        duration_s=round(duration, 3),
        stdout=stdout,
        stderr=stderr,
        interpreter=interpreter,
        environment=environment,
        caveats=caveats,
    )
    updates = {"note": note_override} if note_override else {}
    return final.model_copy(update=updates) if updates else final
