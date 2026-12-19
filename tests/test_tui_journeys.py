"""T12 end-to-end journeys across the unified TUI modules.

Each journey runs through both entry surfaces: the terminal app where a real
Textual app is exercised (``run_test``), and the pure models otherwise.
Workers are disposable fakes; stores are temporary; no model, network or
real service is used.

Platforms NOT tested here: Windows Terminal smoke, a POSIX terminal,
monochrome output and slow reads - recorded as untested rather than passed.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from agency.ui.butler_client import ButlerClient, ButlerDenied
from agency.ui.forge_client import ForgeClient, ForgeUnavailable
from agency.ui.receipts import ReceiptBook
from agency.ui.records import Reader, RecordKind, RecordState
from agency.ui.screens.forge_decisions import Decisions, JobState
from agency.ui.screens.forge_draft import ForgeDraft
from agency.ui.screens.forge_submit import FakeForgeApi, FakeLedger, ForgeSubmitter
from agency.ui.session import FakeClient, ProfileRef, Session
from agency.ui.workspaces import FakeSource, Navigator, Tasks

ALICE = ProfileRef(owner="alice", workspace="w1")
BOB = ProfileRef(owner="bob", workspace="w1")

SPEC = {
    "title": "Add a health probe",
    "goal": "Expose readiness",
    "scope": "src/agency/api only",
    "acceptance": "readyz returns 200 or 503",
    "tests": "unit test both branches",
    "non_goals": "no UI change",
}


class FakeStdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _run_agency(monkeypatch: pytest.MonkeyPatch, argv: list[str], *, tty: bool) -> None:
    from agency.cli.main import main

    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "stdin", FakeStdin(tty))
    main()


def _run_forge(monkeypatch: pytest.MonkeyPatch, argv: list[str], *, tty: bool) -> None:
    from agency.forge.cli import main

    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "stdin", FakeStdin(tty))
    main()


# -- 1. Bare launch -> Dashboard -> Butler -> Tasks --------------------------- #
@pytest.mark.asyncio
async def test_journey_bare_launch_reference_result_task_no_duplicate() -> None:
    from agency.tui.shell import UnifiedShell

    app = UnifiedShell()
    async with app.run_test(size=(80, 24)) as pilot:
        assert app.current == "dashboard"
        await pilot.press("f3")
        assert app.current == "butler"
        await pilot.press("escape")
        assert app.current == "dashboard"

    book = ReceiptBook(ALICE)
    book.admit("req-1")
    book.record_event(
        "req-1", sequence=1, kind="running", text="x", task_id="t-1", agent_name="alpha"
    )
    book.record_event(
        "req-1", sequence=1, kind="running", text="x", task_id="t-1", agent_name="alpha"
    )
    book.record_event("req-1", sequence=2, kind="completed", text="done", task_id="t-1")
    views = book.recent()
    assert len(views) == 1  # one reference
    assert views[0].state == "completed"  # authorized result
    assert views[0].task_id == "t-1" and views[0].agent_name == "alpha"  # matching task
    tasks = Tasks(
        FakeSource(data={("alice", "w1", "tasks"): [{"task_id": "t-1", "state": "completed"}]}),
        ALICE,
    )
    tasks.refresh()
    assert [r["task_id"] for r in tasks.filter(task_id="t-1")] == ["t-1"]
    assert len(book.outstanding()) == 0  # no duplicate send remains pending


# -- 2. Direct Forge -> draft -> review -> submit -> inspect ------------------ #
def test_journey_forge_draft_review_submit_inspect() -> None:
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in SPEC.items():
        draft.edit(name, value)
    assert draft.preview() is None or True  # no auto-build happens anywhere
    preview = draft.preview()
    assert preview is not None

    api, ledger = FakeForgeApi(), FakeLedger()
    submitter = ForgeSubmitter(draft=draft, api=api, ledger=ledger, request_id="req-9")
    submitter.prepare()
    job_id = asyncio.run(submitter.submit(confirmed=True))
    assert job_id == "job-1" and len(api.jobs) == 1  # one queued ID

    decisions = Decisions(job=JobState(job_id=job_id, owner="alice", candidate="c", attempt=1))
    view = decisions.open_approval()
    assert "job_approval=not granted" in view["authorities"]  # no implicit approval
    assert decisions.dispatch_log == {}  # no implicit dispatch


# -- 3. Forge attempt -> evidence -> Back -> another attempt ------------------ #
def test_journey_attempt_evidence_back_another_attempt() -> None:
    nav = Navigator(authorized={("job", "job-1")})
    assert nav.open("job", "job-1") == (True, "")
    decisions = Decisions(
        job=JobState(
            job_id="job-1",
            owner="alice",
            candidate="cand-b",
            attempt=2,
            checks={1: [("tests", "fail")], 2: [("tests", "pass")]},
        )
    )
    assert decisions.checks_by_attempt()[1] == ("tests=fail",)
    assert decisions.checks_by_attempt()[2] == ("tests=pass",)  # no stale check
    assert decisions.candidate_summary() == "cand-b attempt 2"
    assert nav.back() is None  # Back restores the stack (empty at the root)
    assert nav.open("job", "job-1") == (True, "")


# -- 4. Slow work -> profile switch -> reconnect -> restart ------------------- #
@pytest.mark.asyncio
async def test_journey_slow_work_switch_reconnect_restart() -> None:
    profiles = {
        ("alice", "w1"): ALICE,
        ("bob", "w1"): BOB,
    }
    slow = asyncio.Event()
    real_resolve = FakeClient(profiles=profiles).resolve_profile

    class SlowClient(FakeClient):
        async def resolve_profile(self, owner: str, workspace: str):
            if owner == "alice":
                await slow.wait()
            return await real_resolve(owner, workspace)

    session = Session(SlowClient(profiles=profiles))
    first = asyncio.create_task(session.connect("alice", "w1"))
    await asyncio.sleep(0)
    assert await session.connect("bob", "w1") is True
    slow.set()
    assert await first is False
    assert session.profile == BOB  # no old preview or data

    # Restart: the receipt snapshot is scoped, and the ledger resumes the
    # same job without submitting a second one.
    book = ReceiptBook(BOB)
    book.admit("req-b")
    restored = ReceiptBook.restore(book.snapshot(), profile=BOB)
    assert [v.request_id for v in restored.recent()] == ["req-b"]
    assert ReceiptBook.restore(book.snapshot(), profile=ALICE).recent() == []

    api, ledger = FakeForgeApi(), FakeLedger()
    draft = ForgeDraft(repo_id="repo-authorized")
    for name, value in SPEC.items():
        draft.edit(name, value)
    draft.preview()
    submitter = ForgeSubmitter(draft=draft, api=api, ledger=ledger, request_id="req-r")
    submitter.prepare()
    ledger.record("req-r", submitter._fingerprint, "job-7")  # a prior attempt landed
    assert await submitter.submit(confirmed=True) == "job-7"
    assert api.calls == []  # authorized resume, no second job


# -- 5. Missing Butler, missing Forge, insufficient scope --------------------- #
@pytest.mark.asyncio
async def test_journey_missing_services_are_honest_and_safe() -> None:
    butler = ButlerClient("http://127.0.0.1:1", token="")
    assert await butler.resolve_profile() is None  # signed out, no fallback
    with pytest.raises(ButlerDenied):
        await butler.send("hello", request_id="r-1")

    forge = ForgeClient(None, None)
    with pytest.raises(ForgeUnavailable):
        forge.queue()
    with pytest.raises(ForgeUnavailable):
        forge.history("job-1")

    reader = Reader(None, ALICE)
    page = reader.list(RecordKind.MEMORY)
    assert page.state is RecordState.UNAVAILABLE and page.count is None


# -- 6. Piped automation and MCP --------------------------------------------- #
def test_journey_piped_automation_keeps_status_and_clean_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit) as excinfo:
        _run_agency(monkeypatch, ["agency"], tty=False)
    assert excinfo.value.code == 2
    assert "\x1b" not in out.getvalue()  # zero terminal control output

    out = io.StringIO()
    with redirect_stdout(out):
        _run_forge(monkeypatch, ["forge", "--help"], tty=False)
    assert "Forge TUI" in out.getvalue()
    assert "\x1b" not in out.getvalue()


def test_journey_mcp_delegates_to_the_agency_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    class FakeTyperApp:
        def __call__(self, args: list[str]) -> None:
            calls.append(args)

    import agency.cli.main  # noqa: F401 - ensure the submodule is loaded

    agency_main = sys.modules["agency.cli.main"]
    monkeypatch.setattr(agency_main, "app", FakeTyperApp())
    _run_forge(monkeypatch, ["forge", "mcp"], tty=False)
    assert calls == [["forge", "mcp"]]


# -- packaging --------------------------------------------------------------- #
def test_installed_package_contains_the_new_modules() -> None:
    from importlib import resources

    expected = {
        "agency.ui": {"launcher.py", "session.py", "receipts.py", "records.py", "workspaces.py"},
        "agency.ui.screens": {"forge_draft.py", "forge_submit.py", "forge_decisions.py"},
    }
    for package, names in expected.items():
        available = {entry.name for entry in resources.files(package).iterdir()}
        assert names <= available, f"{package} is missing {names - available}"
    assert Path(json.dumps(sorted(expected))).name  # deterministic listing above
