"""C06 - test what the user sees through the existing browser harness.

Runs the Node Playwright journey for the shopping-list fixture in
``tests/fixtures/forge_c06_shopping_list``. The worktree has no
``node_modules``, so the journey borrows the main checkout's
``@playwright/test`` install read-only; browser binaries come from the
standard ms-playwright cache.

Missing node, package or browser is a FAILURE, never a skip: missing
browser means missing evidence. Screenshots and console errors go to an
evaluator-only temp directory whose path is printed with the result.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "forge_c06_shopping_list"
JOURNEY = FIXTURE_DIR / "journey.cjs"
EVIDENCE_ENV = "FORGE_C06_EVIDENCE_DIR"
PLAYWRIGHT_PACKAGE = Path("gui") / "node_modules" / "@playwright" / "test" / "package.json"
MISSING_EVIDENCE = "missing browser means missing evidence"


def _git_common_dir() -> Path | None:
    """Main checkout root as reported by git, when git is available."""
    git = shutil.which("git")
    if git is None:
        return None
    result = subprocess.run(
        [git, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=FIXTURE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).parent


def _main_checkout() -> Path | None:
    """The checkout that owns the existing Playwright install."""
    candidates: list[Path] = []
    if env := os.environ.get("AGENCY_MAIN_CHECKOUT"):
        candidates.append(Path(env))
    if common := _git_common_dir():
        candidates.append(common)
    worktree = Path(__file__).resolve().parents[1]
    candidates.extend([worktree, worktree.parent])
    for candidate in candidates:
        if (candidate / PLAYWRIGHT_PACKAGE).is_file():
            return candidate
    return None


def _browsers_dir() -> Path:
    if override := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return Path(override)
    if os.name == "nt" and (local := os.environ.get("LOCALAPPDATA")):
        return Path(local) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"


def _has_chromium(browsers: Path) -> bool:
    return browsers.is_dir() and any(
        entry.is_dir() and entry.name.startswith("chromium") for entry in browsers.iterdir()
    )


def test_shopping_list_journey_in_real_browser() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.fail(
            f"node is not installed, so the browser journey cannot run ({MISSING_EVIDENCE})"
        )
    checkout = _main_checkout()
    if checkout is None:
        pytest.fail(
            "no checkout with gui/node_modules/@playwright/test was found; "
            f"set AGENCY_MAIN_CHECKOUT ({MISSING_EVIDENCE})"
        )
    browsers = _browsers_dir()
    if not _has_chromium(browsers):
        pytest.fail(
            f"no Chromium build under {browsers}; run `npx playwright install chromium` "
            f"({MISSING_EVIDENCE})"
        )

    evidence_dir = Path(tempfile.mkdtemp(prefix="forge-c06-"))
    env = os.environ.copy()
    env[EVIDENCE_ENV] = str(evidence_dir)
    env["AGENCY_PLAYWRIGHT_MODULE"] = str(
        checkout / "gui" / "node_modules" / "@playwright" / "test"
    )
    result = subprocess.run(
        [node, str(JOURNEY)],
        cwd=str(FIXTURE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        env=env,
        check=False,
    )
    report = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\nevidence: {evidence_dir}"
    if result.returncode != 0:
        pytest.fail(f"browser journey exited {result.returncode}\n{report}")

    summary_path = evidence_dir / "summary.json"
    assert summary_path.is_file(), f"journey wrote no summary.json\n{report}"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["ok"] is True, f"journey did not report success: {summary}\n{report}"

    profiles = summary["profiles"]
    assert set(profiles) == {"desktop", "mobile"}, f"expected desktop and mobile runs: {profiles}"
    assert all(entry["ok"] for entry in profiles.values()), f"a profile failed: {profiles}"
    assert profiles["mobile"]["viewport"]["width"] < profiles["desktop"]["viewport"]["width"], (
        f"mobile must use a narrower viewport than desktop: {profiles}"
    )

    breaks = summary["persistenceBreak"]
    assert set(breaks) == {"desktop", "mobile"}, (
        f"expected a persistence break per profile: {breaks}"
    )
    assert all(entry.get("observed") is True for entry in breaks.values()), (
        f"the deliberate persistence break must be observed: {breaks}"
    )
    assert all(entry.get("itemSurvivedReload") is False for entry in breaks.values()), (
        f"a broken-persistence item survived reload: {breaks}"
    )

    console_errors = summary["consoleErrors"]
    assert console_errors, "journey recorded no console-error evidence"
    assert all(errors == [] for errors in console_errors.values()), (
        f"console errors were observed: {console_errors}\n{report}"
    )

    screenshots = [Path(path) for path in summary["screenshots"]]
    assert len(screenshots) >= 10, f"expected screenshots for every step: {screenshots}"
    missing = [str(path) for path in screenshots if not path.is_file()]
    assert missing == [], f"screenshots missing on disk: {missing}"
