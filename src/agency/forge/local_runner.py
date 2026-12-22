"""Deterministic local Forge runner: a real patch, real gates, no paid provider.

Applies a fixed tiny patch inside the same isolated worktree used by
``run_external_agent``, then lets the existing inspection/security/test/heuristic
review gates compute the verdict. Used only to seed operational metrics; it
never authorizes merge or release and never claims live striker performance.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

from agency.forge.external_agent import ExternalAgentReport, run_external_agent
from agency.forge.metrics import compute_metrics
from agency.forge.orchestration import make_blacksmith_ops

CAVEAT = "local_deterministic_jobs"

SEED_DIR = "forge_seed_demo"
SEED_TEST_PATH = f"{SEED_DIR}/test_seed_math.py"
DEFAULT_JOBS = 3
MAX_JOBS = 20

_MODULE_SOURCE = "def add(a: int, b: int) -> int:\n    return a + b\n"
_TEST_SOURCE = "from seed_math import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
_PATCH_SCRIPT = (
    "from pathlib import Path\n"
    f"d = Path({SEED_DIR!r})\n"
    "d.mkdir(exist_ok=True)\n"
    f"(d / 'seed_math.py').write_text({_MODULE_SOURCE!r}, encoding='utf-8')\n"
    f"(d / 'test_seed_math.py').write_text({_TEST_SOURCE!r}, encoding='utf-8')\n"
)


def run_local_patch_agent(
    repo_root: str | Path,
    command: object,
    task: str,
    **kwargs: Any,
) -> ExternalAgentReport:
    """Apply the fixed patch in an isolated worktree; return the gated report."""
    del command  # a local patch needs no external agent command.
    kwargs.setdefault("cleanup", True)
    # Force the deterministic heuristic reviewer: no provider call on this path.
    # run_review() only builds an LLM when none was supplied by the caller.
    with patch("agency.forge.reviewer.build_review_llm", return_value=None):
        report = run_external_agent(
            repo_root,
            [sys.executable, "-c", _PATCH_SCRIPT],
            task,
            **kwargs,
        )
    return report.model_copy(
        update={
            "note": (
                "Deterministic local patch run; Forge gates computed the verdict. "
                "No external agent or paid provider was used."
            ),
            "caveats": (*report.caveats, "local_deterministic"),
        }
    )


def seed_local_metrics(
    db: str | Path,
    repo: str | Path,
    jobs: int = DEFAULT_JOBS,
) -> dict[str, Any]:
    """Submit and dispatch bounded local jobs, then read metrics from the DB."""
    if not 1 <= jobs <= MAX_JOBS:
        raise ValueError(f"jobs must be in [1, {MAX_JOBS}], got {jobs}")
    root = str(Path(repo).resolve())
    ops = make_blacksmith_ops(db, runner=run_local_patch_agent, max_retries=0)
    try:
        seed_ids: list[str] = []
        for index in range(jobs):
            job = ops.submit(
                f"local seed {index + 1}",
                "Apply the deterministic local patch and verify it with the Forge gates.",
                root,
                test_paths=(SEED_TEST_PATH,),
                language="local-deterministic",
                scope="docs",
            )
            seed_ids.append(job.job_id)
        for job_id in seed_ids:
            ops.dispatch_submitted(job_id)
    finally:
        ops.close()
    metrics = compute_metrics(db)
    return {
        "caveat": CAVEAT,
        "note": (
            "Metrics from deterministic local patch jobs; not live striker "
            "performance and not a measure of any paid provider."
        ),
        "jobs_submitted": jobs,
        "metrics": metrics.model_dump(mode="json"),
    }
