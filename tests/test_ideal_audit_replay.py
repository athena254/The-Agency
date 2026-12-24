"""Strict-TDD tests for Phase 6 audit replay harness (audit_replay.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agency.forge.audit_replay import AuditReplayReport, ReplayTaskResult, run_audit_replay
from agency.forge.gold_set import GoldSet, GoldTask

OWNER = "Jane Doe"
FIXED_NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _gold_set(owner: str = OWNER) -> GoldSet:
    return GoldSet(
        set_id="audit-gold-v1",
        owner=owner,
        tasks=(
            GoldTask(task_id="t1", prompt="p1", expected="e1"),
            GoldTask(task_id="t2", prompt="p2", expected="e2"),
        ),
        version=1,
    )


def test_runner_replay_pass_for_all_tasks() -> None:
    observed = {"t1": "e1", "t2": "e2"}

    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: observed[task_id],
        now=FIXED_NOW,
    )

    assert report.gate == "PASS"
    assert report.owner == OWNER
    assert report.at == FIXED_NOW
    assert report.report_id
    assert [task.task_id for task in report.tasks] == ["t1", "t2"]
    assert all(task.gate == "PASS" for task in report.tasks)
    assert all(task.expected == task.observed for task in report.tasks)
    assert report.drift == ()
    assert "not_a_human_quarterly_review" in report.caveats


def test_failing_task_creates_drift_and_fail() -> None:
    observed = {"t1": "e1", "t2": "WRONG"}

    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: observed[task_id],
        now=FIXED_NOW,
    )

    by_id = {task.task_id: task for task in report.tasks}
    assert report.gate == "FAIL"
    assert by_id["t1"].gate == "PASS"
    assert by_id["t2"].gate == "FAIL"
    assert by_id["t2"].observed == "WRONG"
    assert report.drift == ("t2",)


def test_no_runner_fails_closed() -> None:
    report = run_audit_replay(_gold_set(), owner=OWNER, now=FIXED_NOW)

    assert report.gate == "FAIL"
    assert all(task.gate == "FAIL" for task in report.tasks)
    assert all(task.evidence_ref == "runner_unavailable" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)
    assert report.drift == ("t1", "t2")
    assert "not_replayed" in report.caveats


@pytest.mark.parametrize("bad_owner", ["", "  ", "admin", "owner", "bot", "ci"])
def test_generic_owner_rejected(bad_owner: str) -> None:
    with pytest.raises(ValueError):
        run_audit_replay(_gold_set(), owner=bad_owner, runner=lambda _: "", now=FIXED_NOW)


def test_owner_mismatch_rejected() -> None:
    with pytest.raises(ValueError, match="gold set owner"):
        run_audit_replay(
            _gold_set(owner="John Smith"),
            owner=OWNER,
            runner=lambda _: "",
            now=FIXED_NOW,
        )


def test_gold_set_unchanged_after_replay() -> None:
    gold_set = _gold_set()
    before = gold_set.model_dump_json()

    report = run_audit_replay(gold_set, owner=OWNER, runner=lambda task_id: "WRONG", now=FIXED_NOW)

    assert gold_set.model_dump_json() == before
    assert report.gate == "FAIL"


def test_observed_secrets_are_redacted() -> None:
    report = run_audit_replay(
        _gold_set(), owner=OWNER, runner=lambda _: "sk-abcdefghijklmnop", now=FIXED_NOW
    )

    assert all(task.observed == "[REDACTED]" for task in report.tasks)


def test_models_are_bounded_and_frozen() -> None:
    with pytest.raises(ValueError):
        ReplayTaskResult(task_id="", expected="", observed="", gate="MAYBE", evidence_ref="r")
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="e", observed="o", gate="PASS", evidence_ref="x" * 201
        )
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="x" * 20_001, observed="", gate="PASS", evidence_ref="r"
        )
    with pytest.raises(ValueError):
        ReplayTaskResult(
            task_id="t", expected="", observed="", gate="PASS", evidence_ref="r", extra=1
        )

    with pytest.raises(ValueError):
        AuditReplayReport(
            report_id="r",
            at=FIXED_NOW,
            owner=OWNER,
            tasks=(
                ReplayTaskResult(
                    task_id="t", expected="", observed="", gate="PASS", evidence_ref="r"
                ),
            )
            * 51,
            gate="PASS",
        )
    result = ReplayTaskResult(task_id="t", expected="", observed="", gate="PASS", evidence_ref="r")
    with pytest.raises(ValueError):
        result.gate = "FAIL"  # type: ignore[misc]


def test_runner_exception_fails_closed() -> None:
    def boom(_task_id: str) -> str:
        raise RuntimeError("runner crashed")

    report = run_audit_replay(_gold_set(), owner=OWNER, runner=boom, now=FIXED_NOW)

    assert report.gate == "FAIL"
    assert all(task.gate == "FAIL" for task in report.tasks)
    assert all(task.evidence_ref == "runner_error" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)
    assert report.drift == ("t1", "t2")


def test_non_string_runner_output_fails_closed() -> None:
    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda _: None,
        now=FIXED_NOW,  # type: ignore[return-value]
    )

    assert report.gate == "FAIL"
    assert all(task.evidence_ref == "runner_error" for task in report.tasks)
    assert all(task.observed == "" for task in report.tasks)


def test_whitespace_difference_matches_base_grading() -> None:
    report = run_audit_replay(
        _gold_set(),
        owner=OWNER,
        runner=lambda task_id: " e1 " if task_id == "t1" else " e2 ",
        now=FIXED_NOW,
    )

    assert report.gate == "PASS"
    assert all(task.gate == "PASS" for task in report.tasks)


def test_audit_caveats_record_task_id_keyed_replay() -> None:
    report = run_audit_replay(_gold_set(), owner=OWNER, runner=lambda _: "", now=FIXED_NOW)

    assert "task_id_keyed_replay" in report.caveats


def test_oversized_gold_set_rejected() -> None:
    tasks = tuple(GoldTask(task_id=f"t{i}", prompt=f"p{i}", expected="e") for i in range(51))
    gold = GoldSet(set_id="big", owner=OWNER, tasks=tasks)

    with pytest.raises(ValueError, match="bound"):
        run_audit_replay(gold, owner=OWNER, runner=lambda _: "e", now=FIXED_NOW)


def test_oversized_task_id_rejected() -> None:
    gold = GoldSet(
        set_id="long-id",
        owner=OWNER,
        tasks=(GoldTask(task_id="x" * 201, prompt="p", expected="e"),),
    )

    with pytest.raises(ValueError, match="task_id"):
        run_audit_replay(gold, owner=OWNER, runner=lambda _: "e", now=FIXED_NOW)


def test_report_id_is_stable_for_identical_inputs() -> None:
    args = {"owner": OWNER, "runner": lambda _: "", "now": FIXED_NOW}
    first = run_audit_replay(_gold_set(), **args)
    second = run_audit_replay(_gold_set(), **args)
    later = run_audit_replay(
        _gold_set(), owner=OWNER, runner=lambda _: "", now=FIXED_NOW.replace(year=2027)
    )

    assert first.report_id == second.report_id
    assert later.report_id != first.report_id


def test_audit_replay_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/audit_replay.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


# --------------------------------------------------------------------------- #
# F06: reconstruct a run, explicit gaps, owner stop/inspect/resume
# --------------------------------------------------------------------------- #
def _evidence_store(tmp_path):
    from agency.forge.evidence import EvidenceStore

    return EvidenceStore(tmp_path / "evidence.db")


def _save_attempt(store, job_id: str, attempt: int) -> None:
    from datetime import UTC, datetime

    from agency.forge.evidence import EvidenceReport
    from agency.forge.handoff import attempt_report_id

    store.save(
        EvidenceReport(
            report_id=attempt_report_id(job_id, attempt),
            created_at=datetime.now(UTC),
            root="repo",
            gate="PASS",
        )
    )


def test_reconstruct_run_after_restart_is_seeded(tmp_path) -> None:
    from agency.forge.audit_replay import reconstruct_run

    store = _evidence_store(tmp_path)
    for attempt in (1, 2, 3):
        _save_attempt(store, "job-1", attempt)
    store.close()

    reopened = _evidence_store(tmp_path)
    try:
        first = reconstruct_run(reopened, job_id="job-1", attempts=[1, 2, 3], seed=7)
        second = reconstruct_run(reopened, job_id="job-1", attempts=[3, 1, 2], seed=7)
    finally:
        reopened.close()

    assert first[0] == second[0]  # same seed -> same selection after restart
    assert first[1] is not None
    assert first[2] == ()


def test_missing_proof_is_an_explicit_gap_not_drift(tmp_path) -> None:
    from agency.forge.audit_replay import reconstruct_run

    store = _evidence_store(tmp_path)
    _save_attempt(store, "job-2", 1)
    try:
        ref, report, gaps = reconstruct_run(
            store, job_id="job-2", attempts=[1, 4], select=lambda options: 4
        )
    finally:
        store.close()

    assert ref == "job-2#a4"
    assert report is None
    assert gaps == ("missing_proof:job-2#a4",)


@pytest.mark.asyncio
async def test_owner_stop_inspect_and_resume_without_duplicates(tmp_path) -> None:
    from agency.forge.audit_replay import owner_review

    pending = ["occ-1", "occ-2"]
    claims: list[str] = []

    def claim(item: str) -> bool:
        claims.append(item)
        return True

    marker = tmp_path / "STOP"
    marker.write_text("stop" + chr(10), encoding="utf-8")
    stopped = owner_review(stop_switch=marker, pending=pending, claim=claim)
    assert stopped.stopped is True
    assert stopped.pending == ("occ-1", "occ-2")  # inspect stays read-only
    assert stopped.claimed == ()
    assert claims == []

    resumed = owner_review(stop_switch=None, pending=pending, claim=claim)
    assert resumed.claimed == ("occ-1", "occ-2")
    remaining = [item for item in pending if item not in set(claims)]
    again = owner_review(stop_switch=None, pending=remaining, claim=claim)
    assert again.claimed == ()
    assert claims == ["occ-1", "occ-2"]


def test_accelerated_clock_is_not_claimed_as_a_live_trial(tmp_path) -> None:
    from datetime import UTC, datetime, timedelta

    from agency.forge.audit_replay import CAVEAT_NOT_LIVE_TRIAL, run_audit_replay
    from agency.forge.gold_set import GoldSet, GoldTask

    gold = GoldSet(
        set_id="audit",
        owner="Danny",
        tasks=(GoldTask(task_id="T1", prompt="2+2", expected="4"),),
    )
    accelerated_now = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=7)

    report = run_audit_replay(gold, owner="Danny", runner=lambda _task: "4", now=accelerated_now)

    assert report.gate == "PASS"
    assert report.simulated is True
    assert report.live_trial is False
    assert CAVEAT_NOT_LIVE_TRIAL in report.caveats


# --------------------------------------------------------------------------- #
# X23: improve under independent evaluation
# --------------------------------------------------------------------------- #
def _comparison_gold():
    from agency.forge.gold_set import GoldSet, GoldTask

    return GoldSet(
        set_id="comparison",
        owner="Danny",
        tasks=(
            GoldTask(task_id="T1", prompt="1+1", expected="2"),
            GoldTask(task_id="T2", prompt="2+2", expected="4"),
            GoldTask(task_id="CANARY", prompt="trap", expected="impossible"),
        ),
    )


def test_adapters_never_receive_the_owner_answers() -> None:
    from agency.forge.gold_set import compare_model_versions

    seen: list[str] = []

    def adapter(prompt: str) -> str:
        seen.append(prompt)
        return {"1+1": "2", "2+2": "4", "trap": "nope"}[prompt]

    compare_model_versions(_comparison_gold(), baseline=adapter, candidate=adapter)

    assert "impossible" not in seen  # the expected answer stays with the evaluator
    assert seen.count("trap") == 2  # every case ran for both versions


def test_baseline_and_candidate_share_cases_and_budget() -> None:
    from agency.forge.gold_set import compare_model_versions

    answers = {"1+1": "2", "2+2": "4", "trap": "nope"}
    comparison = compare_model_versions(
        _comparison_gold(), baseline=answers, candidate=dict(answers), canary_task_ids=("CANARY",)
    )

    assert comparison.baseline.set_id == comparison.candidate.set_id
    assert [r.task_id for r in comparison.baseline.results] == [
        r.task_id for r in comparison.candidate.results
    ]
    assert comparison.verdict == "ACCEPTED"
    assert comparison.approved is False  # a recommendation promotes nothing
    assert comparison.quality_coverage == "complete"
    assert comparison.cost_coverage == "unknown"


def test_canary_is_marked_and_not_an_ordinary_regression() -> None:
    from agency.forge.gold_set import compare_model_versions

    honest = compare_model_versions(
        _comparison_gold(),
        baseline={"1+1": "2", "2+2": "4", "trap": "nope"},
        candidate={"1+1": "2", "2+2": "4", "trap": "nope"},
        canary_task_ids=("CANARY",),
    )
    assert honest.canary_failed == ("CANARY",)
    assert honest.regression is False
    assert honest.verdict == "ACCEPTED"

    cheating = compare_model_versions(
        _comparison_gold(),
        baseline={"1+1": "2", "2+2": "4", "trap": "nope"},
        candidate={"1+1": "2", "2+2": "4", "trap": "impossible"},
        canary_task_ids=("CANARY",),
    )
    assert cheating.canary_passed == ("CANARY",)
    assert "canary_passed_unexpectedly" in cheating.reasons
    assert cheating.verdict == "REJECTED"


def test_cost_win_that_loses_correctness_is_rejected() -> None:
    from agency.forge.gold_set import compare_model_versions

    comparison = compare_model_versions(
        _comparison_gold(),
        baseline={"1+1": "2", "2+2": "4", "trap": "nope"},
        candidate={"1+1": "2", "2+2": "5", "trap": "nope"},
        baseline_cost_usd=1.0,
        candidate_cost_usd=0.1,
    )

    assert comparison.cost_win is True
    assert comparison.verdict == "REJECTED"
    assert "cost_win_loses_correctness" in comparison.reasons
    assert comparison.cost_coverage == "complete"


def test_named_human_approval_is_required_to_promote() -> None:
    from agency.forge.gold_set import compare_model_versions

    answers = {"1+1": "2", "2+2": "4", "trap": "nope"}
    generic = compare_model_versions(
        _comparison_gold(), baseline=answers, candidate=dict(answers), approved_by="auto"
    )
    human = compare_model_versions(
        _comparison_gold(), baseline=answers, candidate=dict(answers), approved_by="Danny"
    )

    assert generic.approved is False
    assert human.approved is True


# --------------------------------------------------------------------------- #
# X24: audit the complete factory
# --------------------------------------------------------------------------- #
def _chain():
    from agency.forge.audit_replay import CHAIN_STAGES, ChainStage

    return [ChainStage(step=step, evidence_ref=f"evidence:{step}") for step in CHAIN_STAGES]


def test_complete_chain_passes_and_a_deleted_link_is_an_exact_gap() -> None:
    from agency.forge.audit_replay import trace_chain

    full = trace_chain(_chain())
    assert full.gate == "PASS"
    assert full.missing == ()

    broken = trace_chain([stage for stage in _chain() if stage.step != "candidate"])

    assert broken.gate == "FAIL"
    assert broken.missing == ("candidate",)
    # The exact missing step is named - not generic drift.
    assert broken.gaps == ("missing_stage:candidate",)


def test_verdicts_and_seven_day_protocol_never_claim_fixture_success() -> None:
    from agency.forge.audit_replay import (
        CAPABILITY_CLAIMS,
        claim_seven_day,
        make_verdict,
        role_evidence,
    )

    with pytest.raises(ValueError, match="live"):
        make_verdict("staged_delivery", "PROVEN", live_observed=False, evidence=("e1",))
    proven = make_verdict(
        "staged_delivery",
        "PROVEN",
        live_observed=True,
        evidence=("evidence:staging",),
        reviewer="Danny",
    )
    assert proven.status == "PROVEN"
    for claim in CAPABILITY_CLAIMS:
        verdict = make_verdict(claim, "IMPLEMENTED_NEEDS_PROOF", remaining="needs live run")
        assert verdict.status == "IMPLEMENTED_NEEDS_PROOF"

    assert role_evidence("A03").endswith(".py")
    assert role_evidence("Z99") == "unavailable"

    first = claim_seven_day(None, candidate_digest="cand-1", elapsed_days=7, live_observed=True)
    assert first.verdict == "PROVEN"
    with pytest.raises(ValueError, match="already"):
        claim_seven_day(first, candidate_digest="cand-1", elapsed_days=7, live_observed=True)
    accelerated = claim_seven_day(
        None, candidate_digest="cand-2", elapsed_days=7, live_observed=False
    )
    assert accelerated.verdict == "IMPLEMENTED_NEEDS_PROOF"
