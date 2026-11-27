"""Bounded, read-only repository onboarding for Phase 0a.

Pure Python: no shelling out, no dynamic code execution, no dynamic imports.
Never reads secret files or environment values into its report.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

BoundedStr = Annotated[str, StringConstraints(max_length=200)]

MAX_STR = 200
MAX_LANGUAGES = 20
MAX_EVIDENCE = 20
MAX_CONFIG_CHARS = 8192

SKIP_DIRS = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)

EXT_LANG = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".sh": "shell",
    ".bash": "shell",
    ".sql": "sql",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
}

PYTEST_CMD = "python -m pytest"
RUFF_CMD = "python -m ruff check ."


class AdapterDraft(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo_path: BoundedStr
    languages: list[BoundedStr] = Field(default_factory=list, max_length=MAX_LANGUAGES)
    test_command: BoundedStr | None = None
    lint_command: BoundedStr | None = None
    ci_detected: bool = False
    readme_present: bool = False
    last_activity_days: int | None = None
    revival_mode: bool = False
    evidence: list[BoundedStr] = Field(default_factory=list, max_length=MAX_EVIDENCE)


def detect_revival_mode(draft: AdapterDraft) -> bool:
    """True for a stale repo with no CI and no known test command."""
    return (
        draft.ci_detected is False
        and draft.test_command is None
        and (draft.last_activity_days is None or draft.last_activity_days > 180)
    )


def inspect_repository(
    repo: Path,
    *,
    max_files: int = 400,
    max_bytes: int = 2_000_000,
) -> AdapterDraft:
    """Return a bounded, read-only draft describing ``repo``.

    Raises ValueError when ``repo`` is missing or not a directory. All evidence
    strings are fixed templates: file contents are never copied into the report.
    """
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")

    evidence: list[str] = []

    def note(message: str) -> None:
        if len(evidence) < MAX_EVIDENCE and message not in evidence:
            evidence.append(message[:MAX_STR])

    # Bounded file walk; hidden build/CI dirs are pruned, not read.
    languages: set[str] = set()
    scanned_paths: list[Path] = []
    scanned = 0
    cap_files = False
    file_cap = max(0, max_files)
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if scanned >= file_cap:
                cap_files = True
                break
            scanned += 1
            path = Path(root) / name
            scanned_paths.append(path)
            lang = EXT_LANG.get(path.suffix.lower())
            if lang is not None:
                languages.add(lang)
        if cap_files:
            break
    note(f"files_scanned={scanned}")
    if cap_files:
        note("cap_files_reached")

    # Config files are the only files whose contents we read, under a byte budget.
    budget = max(0, max_bytes)
    cap_bytes = False

    def read_cfg(rel: str) -> str | None:
        nonlocal budget, cap_bytes
        target = repo / rel
        if not target.is_file():
            return None
        try:
            size = target.stat().st_size
        except OSError:
            return None
        if size > budget:
            cap_bytes = True
            return None
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        budget -= size
        return text[:MAX_CONFIG_CHARS]

    test_command: str | None = None
    lint_command: str | None = None

    pyproject = read_cfg("pyproject.toml")
    if pyproject is not None:
        if "[tool.pytest" in pyproject:
            test_command = PYTEST_CMD
            note("test_config:pyproject.toml")
        if "[tool.ruff" in pyproject:
            lint_command = RUFF_CMD
            note("lint_config:pyproject.toml")

    if (repo / "pytest.ini").is_file():
        test_command = PYTEST_CMD
        note("test_config:pytest.ini")

    setup_cfg = read_cfg("setup.cfg")
    if setup_cfg is not None and "[tool:pytest]" in setup_cfg:
        test_command = PYTEST_CMD
        note("test_config:setup.cfg")

    tox = read_cfg("tox.ini")
    if tox is not None and ("[pytest]" in tox or "[testenv]" in tox):
        test_command = PYTEST_CMD
        note("test_config:tox.ini")

    package = read_cfg("package.json")
    if package is not None:
        try:
            parsed = json.loads(package)
        except (ValueError, TypeError):
            parsed = None
        scripts = parsed.get("scripts") if isinstance(parsed, dict) else None
        if isinstance(scripts, dict):
            if "test" in scripts and test_command is None:
                test_command = "npm test"
                note("test_config:package.json")
            if "lint" in scripts and lint_command is None:
                lint_command = "npm run lint"
                note("lint_config:package.json")

    makefile = read_cfg("Makefile")
    if makefile is not None:
        targets = {
            line.split(":", 1)[0].strip()
            for line in makefile.splitlines()
            if ":" in line and not line.startswith(("\t", "#"))
        }
        if "test" in targets and test_command is None:
            test_command = "make test"
            note("test_config:Makefile")
        if "lint" in targets and lint_command is None:
            lint_command = "make lint"
            note("lint_config:Makefile")

    if cap_bytes:
        note("cap_bytes_reached")

    ci_detected = (repo / ".github" / "workflows").is_dir() or (repo / ".gitlab-ci.yml").is_file()
    if ci_detected:
        note("ci:present")

    readme_present = any(
        p.is_file() and p.name.lower().startswith("readme") for p in repo.iterdir()
    )
    if readme_present:
        note("readme:present")

    now = time.time()
    last_activity_days: int | None = None
    head_log = repo / ".git" / "logs" / "HEAD"
    if head_log.is_file():
        try:
            lines = [
                ln
                for ln in head_log.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip()
            ]
            if lines:
                stamp = int(lines[-1].split("\t", 1)[0].rsplit(" ", 2)[-2])
                last_activity_days = max(0, int((now - stamp) // 86400))
                note("activity:HEAD_log")
        except (OSError, ValueError, IndexError):
            last_activity_days = None
    if last_activity_days is None and scanned_paths:
        try:
            newest = max((p.stat().st_mtime for p in scanned_paths), default=None)
        except OSError:
            newest = None
        if newest is not None:
            last_activity_days = max(0, int((now - newest) // 86400))
            note("activity:file_mtime")

    draft = AdapterDraft(
        repo_path=str(repo)[:MAX_STR],
        languages=sorted(languages)[:MAX_LANGUAGES],
        test_command=test_command,
        lint_command=lint_command,
        ci_detected=ci_detected,
        readme_present=readme_present,
        last_activity_days=last_activity_days,
        revival_mode=False,
        evidence=evidence,
    )
    return draft.model_copy(update={"revival_mode": detect_revival_mode(draft)})
