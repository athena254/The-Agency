"""Forge submit/receipt atomicity: one job per request key, replay-safe."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.admission.models import PilotError
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.prototype.forge_api import ForgeGateway, ForgeJobRequest


def test_job_and_request_key_are_committed_together(tmp_path: Path) -> None:
    db = tmp_path / "forge.db"
    ops = BlacksmithOps(str(db))
    try:
        job, replayed = ops.submit_once(
            request_key="weather-draft", fingerprint="fp-1", title="Weather tool",
            task="build a weather tool", repo=str(tmp_path),
        )
        assert replayed is False
        assert job.state is JobState.QUEUED

        # Reopening finds both rows: no orphan job from a torn write.
        ops.close()
        ops = BlacksmithOps(str(db))
        again, replayed = ops.submit_once(
            request_key="weather-draft", fingerprint="fp-1", title="Weather tool",
            task="build a weather tool", repo=str(tmp_path),
        )
        assert replayed is True
        assert again.job_id == job.job_id
        with pytest.raises(ValueError):
            ops.submit_once(
                request_key="weather-draft", fingerprint="fp-2", title="Weather tool",
                task="build a weather tool", repo=str(tmp_path),
            )
    finally:
        ops.close()


def test_forge_gateway_replays_without_second_job(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    gateway = ForgeGateway(tmp_path / "gateway.db", repo)
    try:
        payload = ForgeJobRequest(
            request_id="weather-draft", title="Weather tool", task="build a weather tool"
        )
        first, replayed = gateway.submit(
            request_id="weather-draft", fingerprint="fp-1", payload=payload
        )
        second, replayed_again = gateway.submit(
            request_id="weather-draft", fingerprint="fp-1", payload=payload
        )
        assert replayed is False and replayed_again is True
        assert first["job_id"] == second["job_id"]
        with pytest.raises(PilotError) as conflict:
            gateway.submit(request_id="weather-draft", fingerprint="fp-2", payload=payload)
        assert conflict.value.code == "conflict"
    finally:
        gateway.close()
