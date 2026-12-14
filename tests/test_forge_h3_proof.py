"""H-3(c) proof: Forge runner-kind mismatch never launches a worker.

BlacksmithOps declared with the internal runner kind must refuse a striker
job (external-runner role binding) at dispatch — zero runner invocations.
"""

from __future__ import annotations

from agency.forge.assignment_policy import RUNNER_INTERNAL
from agency.forge.orchestration import BlacksmithOps, JobState
from tests._fake_paths import FAKE_REPO
from tests.test_forge_orchestration import _report


def test_wrong_runner_kind_worker_never_launches(tmp_path) -> None:
    calls: list[object] = []

    def fake_runner(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append((args, kwargs))
        return _report()

    ops = BlacksmithOps(
        str(tmp_path / "forge.db"),
        runner=fake_runner,
        runner_kind=RUNNER_INTERNAL,
    )
    try:
        ops.submit("striker job", "do bounded work", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.BLOCKED
        assert "wrong_runner" in done.failure_detail
        assert calls == []
    finally:
        ops.close()
