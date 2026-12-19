"""T07 Forge read tests: fenced selection, paged history, honest fields.

A fake source stands in for the Butler-exposed Forge read surface. No server,
model or file is involved; every scenario is seeded and deterministic.
"""

from __future__ import annotations

import asyncio
import copy

import pytest

from agency.ui.forge_client import (
    RELEASE_NOT_AUTHORIZED,
    ForgeClient,
    ForgeScreen,
    ForgeUnavailable,
    render_terminal,
    to_web,
)
from agency.ui.session import ProfileRef

ALICE = ProfileRef(owner="alice", workspace="w1")
BOB = ProfileRef(owner="bob", workspace="w1")


class FakeForgeSource:
    """Profile-scoped read surface; deliberately has no write method."""

    def __init__(self) -> None:
        self.jobs: dict[str, list[dict]] = {
            "alice": [
                {
                    "job_id": "job-1",
                    "title": "same title",
                    "state": "running",
                    "stage": "build",
                    "attempt": 2,
                    "candidate": "cand-b",
                    "worker": "",
                    "capacity": "",
                    "updated_at": "10:05",
                    "approval": "",
                    "delivery": "",
                    "checks": [
                        {"name": "lint", "outcome": "pass"},
                        {"name": "tests", "outcome": ""},
                        {"name": "scan", "outcome": "fail"},
                    ],
                    "evidence": [
                        {"evidence_id": "ev-1", "kind": "report", "revoked": False},
                        {"evidence_id": "ev-2", "kind": "log", "revoked": True},
                    ],
                },
                {
                    "job_id": "job-2",
                    "title": "same title",
                    "state": "completed",
                    "stage": "verify",
                    "attempt": 1,
                    "candidate": "cand-a",
                    "worker": "worker-1",
                    "capacity": "2/4",
                    "updated_at": "10:06",
                    "approval": "approved",
                    "delivery": "delivered",
                    "checks": [{"name": "lint", "outcome": "pass"}],
                    "evidence": [],
                },
            ],
            "bob": [
                {
                    "job_id": "job-b",
                    "title": "bob job",
                    "state": "running",
                    "checks": [],
                    "evidence": [],
                }
            ],
        }
        self.event_rows: dict[str, list[dict]] = {
            "job-1": [
                {"sequence": i, "kind": "stage" if i % 2 else "check", "text": f"event {i}"}
                for i in range(1, 61)
            ],
        }
        self.reads = 0

    def list_jobs(self, profile: ProfileRef, limit: int) -> list[dict] | None:
        self.reads += 1
        rows = self.jobs.get(profile.owner)
        return None if rows is None else rows[:limit]

    def get_job(self, profile: ProfileRef, job_id: str) -> dict | None:
        self.reads += 1
        return next((r for r in self.jobs.get(profile.owner, []) if r["job_id"] == job_id), None)

    def events(
        self, profile: ProfileRef, job_id: str, after: int, limit: int
    ) -> tuple[list[dict], int] | None:
        self.reads += 1
        rows = self.event_rows.get(job_id)
        if rows is None or profile.owner != "alice":
            return None
        window = [r for r in rows if r["sequence"] > after][:limit]
        return window, len(rows)


def _screen(profile: ProfileRef = ALICE) -> tuple[ForgeScreen, FakeForgeSource]:
    source = FakeForgeSource()
    return ForgeScreen(ForgeClient(source, profile)), source


def test_direct_entry_by_stable_id() -> None:
    screen, _source = _screen()
    assert asyncio.run(screen.select("job-1")) is True
    assert screen.job is not None and screen.job.job_id == "job-1"
    assert screen.projection()["state"] == "running"


def test_stale_response_after_selection_change_is_dropped() -> None:
    screen, _source = _screen()
    release = asyncio.Event()

    async def slow_lookup(job_id: str):
        if job_id == "job-1":
            await release.wait()
        return screen.client.job(job_id)

    async def run() -> bool:
        first = asyncio.create_task(screen.select("job-1", lookup=slow_lookup))
        await asyncio.sleep(0)
        assert await screen.select("job-2", lookup=slow_lookup) is True
        release.set()
        return await first

    assert asyncio.run(run()) is False  # the late job-1 answer is discarded
    assert screen.job is not None and screen.job.job_id == "job-2"


def test_two_jobs_completing_in_reverse_order_keep_their_events() -> None:
    screen, source = _screen()
    source.event_rows["job-2"] = [{"sequence": 1, "kind": "check", "text": "job-2 done"}]
    asyncio.run(screen.select("job-1"))
    screen.load_history(limit=10)
    job_1_events = list(screen.events)
    asyncio.run(screen.select("job-2"))
    screen.load_history(limit=10)
    assert [e.text for e in screen.events] == ["job-2 done"]  # no bleed from job-1
    assert [e.sequence for e in job_1_events] == sorted(e.sequence for e in job_1_events)


def test_retry_on_another_candidate_is_shown_from_the_record() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    fields = screen.projection()
    assert fields["attempt"] == "2"
    assert fields["candidate"] == "cand-b"


def test_revoked_evidence_stays_visible_but_marked() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    evidence = screen.projection()["evidence"]
    assert "ev-1 (report, valid)" in evidence
    assert "ev-2 (log, revoked)" in evidence


def test_partial_history_is_paged_deduplicated_and_flagged() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    screen.load_history(limit=10)
    assert len(screen.events) == 10 and screen.history_partial is True
    screen.load_history(limit=10)
    assert [e.sequence for e in screen.events] == list(range(1, 21))  # ordered, no dupes
    for _ in range(10):
        screen.load_history(limit=50)
    assert screen.history_partial is False
    assert [e.sequence for e in screen.events] == list(range(1, 61))


def test_approval_and_delivery_unavailable_are_named() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    fields = screen.projection()
    assert fields["approval"] == "Unavailable"
    assert fields["delivery"] == "Unavailable"
    assert fields["worker"] == "Unknown"
    assert fields["capacity"] == "Unknown"


def test_checks_distinguish_pass_not_run_fail() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    checks = screen.projection()["checks"]
    assert "lint=pass" in checks
    assert "tests=Not run" in checks
    assert "scan=fail" in checks


def test_pass_checks_are_never_a_release_badge() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-2"))
    fields = screen.projection()
    assert "pass" in fields["checks"]
    assert fields["release"] == RELEASE_NOT_AUTHORIZED


def test_no_authorized_read_means_unavailable_not_empty() -> None:
    source = FakeForgeSource()
    anon = ForgeClient(source, None)
    with pytest.raises(ForgeUnavailable):
        anon.queue()
    bob = ForgeClient(source, BOB)
    with pytest.raises(ForgeUnavailable):
        bob.history("job-1")  # history is not exposed to bob


def test_two_owners_read_only_their_scope() -> None:
    screen_a, source = _screen(ALICE)
    screen_b = ForgeScreen(ForgeClient(source, BOB))
    assert [j.job_id for j in screen_a.client.queue()] == ["job-1", "job-2"]
    assert [j.job_id for j in screen_b.client.queue()] == ["job-b"]


def test_web_and_terminal_project_the_same_fixture() -> None:
    screen, _source = _screen()
    asyncio.run(screen.select("job-1"))
    fields = screen.projection()
    terminal = render_terminal(fields)
    web = to_web(fields)
    for entry in web["fields"]:
        assert f"{entry['name']}: {entry['value']}" in terminal.splitlines()
    assert len(web["fields"]) == len(fields)


def test_reads_never_write() -> None:
    screen, source = _screen()
    before = copy.deepcopy(source.jobs)
    screen.client.queue()
    asyncio.run(screen.select("job-1"))
    screen.load_history(limit=5)
    screen.append_log("line 1\nline 2", max_lines=1)
    assert source.jobs == before
    assert screen.log_lines == ["line 2"]  # bounded
    assert not any(
        name.startswith(("set", "write", "update", "delete", "create")) for name in dir(source)
    )
