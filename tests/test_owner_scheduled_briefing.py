"""Durable owner briefing: one persisted occurrence, admitted at most once.

The scheduler owns only the durable schedule/occurrence record. The briefing
itself runs through the existing admitted owner path (``OwnerPilotService``),
keyed by the occurrence identity, so a restart or a retry replays the same
admission request instead of creating a second task.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from agency.admission.briefing import (
    BRIEFING_MESSAGE,
    BriefingProfile,
    BriefingScheduler,
)
from agency.admission.models import OwnerPrincipal, OwnerTaskRequest, PilotError
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service, terminal

concrete = concrete_fixture

T0 = datetime(2026, 1, 1, 7, 0, tzinfo=UTC)
PROFILE = BriefingProfile(
    owner_id="owner", transport="local", subject_id="subject", thread_id="thread"
)


class RecordingOwnerPath:
    """Stand-in for the admitted owner path that records request identity."""

    def __init__(self) -> None:
        self.calls: list[tuple[OwnerPrincipal, OwnerTaskRequest]] = []

    async def submit(self, principal: OwnerPrincipal, request: OwnerTaskRequest) -> str:
        self.calls.append((principal, request))
        return f"task-{len(self.calls)}"


async def test_a_due_briefing_fires_once_for_its_window(tmp_path) -> None:
    path = RecordingOwnerPath()
    scheduler = BriefingScheduler(
        tmp_path / "briefing.db",
        profile=PROFILE,
        submit=path.submit,
        clock=lambda: T0 - timedelta(hours=1),
    )
    try:
        schedule = scheduler.configure(cron="0 7 * * *", time_zone="UTC")
        assert schedule.next_run_at == T0

        early = await scheduler.tick(T0 - timedelta(seconds=1))
        assert early.fired == ()
        assert path.calls == []

        due = await scheduler.tick(T0)
        assert len(due.fired) == 1
        occurrence = due.fired[0]
        assert occurrence.state == "running"
        assert occurrence.task_id == "task-1"
        assert due.next_run_at == T0 + timedelta(days=1)

        assert len(path.calls) == 1
        principal, request = path.calls[0]
        assert principal == PROFILE.principal()
        assert request.request_id == occurrence.occurrence_id
        assert request.thread_id == "thread"
        assert request.message == BRIEFING_MESSAGE

        # The same window is never admitted again, even if a tick repeats.
        again = await scheduler.tick(T0 + timedelta(minutes=5))
        assert again.fired == ()
        assert len(path.calls) == 1
        assert [row.state for row in scheduler.history()] == ["running"]
    finally:
        scheduler.close()


async def test_restart_does_not_duplicate_a_fired_window(tmp_path) -> None:
    path = RecordingOwnerPath()
    db = tmp_path / "briefing.db"
    first = BriefingScheduler(db, profile=PROFILE, submit=path.submit, clock=lambda: T0)
    try:
        first.configure(one_off_at=T0)
        fired = await first.tick(T0)
        assert len(fired.fired) == 1
    finally:
        first.close()

    second = BriefingScheduler(
        db,
        profile=PROFILE,
        submit=path.submit,
        clock=lambda: T0 + timedelta(hours=5),
    )
    try:
        report = await second.startup_tick(T0 + timedelta(hours=5))
        assert report.fired == ()
        assert report.missed == ()
        assert len(path.calls) == 1
        assert [row.state for row in second.history()] == ["running"]
    finally:
        second.close()


async def test_a_missed_window_is_reported_not_silently_skipped(tmp_path) -> None:
    path = RecordingOwnerPath()
    scheduler = BriefingScheduler(
        tmp_path / "briefing.db", profile=PROFILE, submit=path.submit, clock=lambda: T0
    )
    try:
        scheduler.configure(one_off_at=T0, grace_s=60)

        report = await scheduler.tick(T0 + timedelta(minutes=10))
        assert report.fired == ()
        assert [row.planned_at for row in report.missed] == [T0]
        assert report.missed[0].state == "missed"
        assert path.calls == []

        history = scheduler.history()
        assert [(row.planned_at, row.state) for row in history] == [(T0, "missed")]

        # A missed window is never fired later by a subsequent tick.
        later = await scheduler.tick(T0 + timedelta(hours=1))
        assert later.fired == ()
        assert path.calls == []
    finally:
        scheduler.close()


async def test_no_authorized_profile_means_no_run(tmp_path) -> None:
    path = RecordingOwnerPath()

    anonymous = BriefingScheduler(tmp_path / "anonymous.db", profile=None, submit=path.submit)
    try:
        with pytest.raises(PilotError) as raised:
            await anonymous.tick(T0)
        assert raised.value.code == "unauthorized"
        assert path.calls == []
    finally:
        anonymous.close()

    # A persisted owner/thread cannot be hijacked by a different profile.
    db = tmp_path / "owned.db"
    owner = BriefingScheduler(db, profile=PROFILE, submit=path.submit, clock=lambda: T0)
    try:
        owner.configure(one_off_at=T0)
    finally:
        owner.close()
    intruder = BriefingScheduler(
        db,
        profile=replace(PROFILE, owner_id="intruder"),
        submit=path.submit,
        clock=lambda: T0,
    )
    try:
        with pytest.raises(PilotError) as denied:
            await intruder.tick(T0)
        assert denied.value.code == "unauthorized"
        assert path.calls == []
    finally:
        intruder.close()


async def test_interrupted_admission_is_reconciled_without_a_fresh_submission(
    tmp_path,
) -> None:
    attempts: list[str] = []

    async def interrupted_once(principal: OwnerPrincipal, request: OwnerTaskRequest) -> str:
        attempts.append(request.request_id)
        if len(attempts) == 1:
            raise RuntimeError("interrupted after the occurrence was claimed")
        return "task-reconciled"

    db = tmp_path / "briefing.db"
    first = BriefingScheduler(db, profile=PROFILE, submit=interrupted_once, clock=lambda: T0)
    try:
        first.configure(one_off_at=T0)
        report = await first.tick(T0)
        assert report.fired == ()
        assert [(row.state, row.error_code) for row in report.failed] == [
            ("claimed", "interrupted")
        ]
    finally:
        first.close()

    # A restart reconciles the interrupted occurrence with the same request
    # identity instead of submitting a new one.
    second = BriefingScheduler(
        db, profile=PROFILE, submit=interrupted_once, clock=lambda: T0 + timedelta(minutes=1)
    )
    try:
        recovered = await second.startup_tick(T0 + timedelta(minutes=1))
        assert len(recovered.fired) == 1
        assert recovered.fired[0].task_id == "task-reconciled"
        assert attempts == [attempts[0], attempts[0]]
        assert [row.state for row in second.history()] == ["running"]
    finally:
        second.close()


async def test_briefing_delivers_one_saved_result_to_the_original_thread(concrete) -> None:
    c = concrete
    service = make_service(c)
    await service.start()
    try:
        _, thread = await service.create_thread(c["owner"], "thread", "Daily briefing")

        async def submit(principal: OwnerPrincipal, request: OwnerTaskRequest) -> str:
            view = await service.submit(principal, request)
            return view.task_id

        scheduler = BriefingScheduler(
            c["tmp_path"] / "briefing.db",
            profile=BriefingProfile(
                owner_id="owner", transport="local", subject_id="subject", thread_id=thread.id
            ),
            submit=submit,
            clock=lambda: T0,
        )
        try:
            scheduler.configure(one_off_at=T0)
            report = await scheduler.tick(T0)
            assert len(report.fired) == 1

            result = await terminal(service, c["owner"], report.fired[0].task_id)
            assert result.state == "COMPLETED"
            messages = await service.list_messages(c["owner"], thread.id)
            assert [message.role for message in messages] == ["user", "assistant"]
            assert messages[0].content == BRIEFING_MESSAGE
        finally:
            scheduler.close()
    finally:
        await service.stop()
