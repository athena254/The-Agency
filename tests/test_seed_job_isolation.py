"""Regression for seed jobs consuming an earlier unrelated queue entry."""

from agency.forge import local_runner
from agency.forge.orchestration import BlacksmithOps, JobState
from tests._fake_paths import FAKE_REPO
from tests.test_forge_routing import _pass_report


def test_seed_local_metrics_dispatches_only_newly_submitted_seed_ids(tmp_path, monkeypatch):
    db = tmp_path / "jobs.db"
    ops = BlacksmithOps(db, runner=lambda *args, **kwargs: _pass_report())
    unrelated = ops.submit("Unrelated", "Leave this alone", FAKE_REPO)
    monkeypatch.setattr(local_runner, "make_blacksmith_ops", lambda *args, **kwargs: ops)
    result = local_runner.seed_local_metrics(db, FAKE_REPO, 2)
    verify = BlacksmithOps(db)
    try:
        assert verify.get(unrelated.job_id).state is JobState.QUEUED
        seeds = [job for job in verify.status().recent if job.job_id != unrelated.job_id]
        assert len(seeds) == 2
        assert all(job.attempts == 1 for job in seeds)
        assert result["jobs_submitted"] == 2
    finally:
        verify.close()
