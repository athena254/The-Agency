"""Tests for the read-only qualification scorecard (E02)."""

from __future__ import annotations

import pytest

from agency.forge.qualification import ManifestCase, build_scorecard


def _case(case_id: str, report_id: str, *, attempts: int = 1, gate: str = "PASS") -> ManifestCase:
    return ManifestCase(
        case_id=case_id,
        report_id=report_id,
        candidate_sha256=f"digest-{case_id}",
        attempts=attempts,
        worker_gate=gate,
        tests_gate="PASS" if gate == "PASS" else "FAIL",
    )


def _ten_case_manifest() -> list[ManifestCase]:
    return [_case(f"case-{i}", f"report-{i}") for i in range(1, 11)]


def _observed_nine() -> list[ManifestCase]:
    rows = [_case(f"case-{i}", f"report-{i}") for i in range(1, 7)]  # 6 first-pass
    rows += [
        _case(f"case-{i}", f"report-{i}", attempts=2)
        for i in (7, 8)  # 2 repaired successes
    ]
    rows.append(_case("case-9", "report-9", attempts=2, gate="FAIL"))  # 1 failure
    # case-10 has no observed report: missing but still in the denominator.
    return rows


def test_ten_case_scorecard_counts() -> None:
    scorecard = build_scorecard(_ten_case_manifest(), _observed_nine())

    assert scorecard.cases == 10
    assert scorecard.observed == 9
    assert scorecard.first_pass == 6
    assert scorecard.repaired_success == 2
    assert scorecard.autonomous_success == 8
    assert scorecard.failed == 1
    assert scorecard.missing == 1
    assert scorecard.missing_cases == ("case-10",)
    assert scorecard.first_pass_rate == pytest.approx(0.6)
    assert scorecard.autonomous_success_rate == pytest.approx(0.8)


def test_repaired_success_is_counted_once_and_not_as_first_pass() -> None:
    scorecard = build_scorecard(
        [_case("case-1", "report-1")],
        [_case("case-1", "report-1", attempts=2)],
    )
    assert scorecard.first_pass == 0
    assert scorecard.repaired_success == 1
    assert scorecard.autonomous_success == 1


def test_missing_report_stays_in_the_denominator() -> None:
    scorecard = build_scorecard(_ten_case_manifest(), _observed_nine())
    assert scorecard.missing == 1
    assert scorecard.autonomous_success_rate < 1.0
    assert "case-10" in scorecard.missing_cases


def test_duplicate_case_ids_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate case id"):
        build_scorecard([_case("case-1", "report-1"), _case("case-1", "report-2")])


def test_one_report_bound_to_two_cases_rejected() -> None:
    with pytest.raises(ValueError, match="bound to two cases"):
        build_scorecard([_case("case-1", "report-1"), _case("case-2", "report-1")])


def test_duplicate_observed_report_ids_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate observed report id"):
        build_scorecard(
            [_case("case-1", "report-1")],
            [_case("case-1", "report-1"), _case("case-1", "report-1")],
        )


def test_candidate_digest_mismatch_rejected() -> None:
    tampered = _case("case-1", "report-1").model_copy(update={"candidate_sha256": "other-digest"})
    with pytest.raises(ValueError, match="candidate digest mismatch"):
        build_scorecard([_case("case-1", "report-1")], [tampered])


# --------------------------------------------------------------------------- #
# E04: qualify the workload (the 30-task x 2-round run is live proof)
# --------------------------------------------------------------------------- #
def test_campaign_matrix_is_frozen_and_digest_detects_change() -> None:
    from agency.forge.qualification import FAMILIES, freeze_campaign_matrix

    matrix = freeze_campaign_matrix()
    assert len(FAMILIES) == 10
    assert len(matrix.cases) == 30
    assert matrix.digest() == freeze_campaign_matrix().digest()
    changed = matrix.model_copy(update={"cases": matrix.cases[:-1]})
    assert changed.digest() != matrix.digest()


def test_tallies_are_exact_and_failures_stay_in_the_denominator() -> None:
    from agency.forge.qualification import freeze_campaign_matrix, run_campaign

    matrix = freeze_campaign_matrix()
    dead = matrix.cases[0].case_id

    def runner(case):
        if case.case_id == dead:
            raise RuntimeError("worker died")
        return "PASS"

    tally = run_campaign(matrix, runner)

    assert tally.total == 30
    assert tally.passed == 29
    assert tally.failed == 1
    assert tally.by_task[dead] == "failed"  # never a pass
    assert tally.by_language["python"]["total"] == 6
    assert sum(bucket["passed"] for bucket in tally.by_language.values()) == 29


def test_independent_review_is_required_and_separate() -> None:
    from agency.forge.qualification import CampaignReview, verify_campaign

    assert "independent_review_missing" in verify_campaign(None, builder_id="builder-1")
    assert "builder_is_reviewer" in verify_campaign(
        CampaignReview(reviewer_id="Builder-1", verified=True), builder_id="builder-1"
    )
    assert "scorecard_not_verified_against_raw_reports" in verify_campaign(
        CampaignReview(reviewer_id="reviewer-2"), builder_id="builder-1"
    )
    assert (
        verify_campaign(
            CampaignReview(reviewer_id="reviewer-2", verified=True), builder_id="builder-1"
        )
        == ()
    )


def test_rounds_stay_separate_and_round_2_is_private() -> None:
    from agency.forge.qualification import (
        build_campaign_report,
        freeze_campaign_matrix,
        tally_campaign,
    )

    round_1 = tally_campaign(freeze_campaign_matrix(1), {})
    round_2 = tally_campaign(freeze_campaign_matrix(2), {})
    report = build_campaign_report(round_1, round_2)

    assert report.round_1.matrix_digest != report.round_2.matrix_digest
    assert set(report.round_1.by_task) & set(report.round_2.by_task) == set()
    assert all(case.startswith("r2-") for case in report.round_2.by_task)
    with pytest.raises(ValueError, match="reuses"):
        build_campaign_report(round_1, round_1)


def test_publish_nothing() -> None:
    from agency.forge.qualification import (
        build_campaign_report,
        freeze_campaign_matrix,
        publish_campaign,
        tally_campaign,
    )

    report = build_campaign_report(tally_campaign(freeze_campaign_matrix(1), {}))

    class _Remote:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def __getattr__(self, name):
            def call(*_a, **_k):
                self.calls.append(name)
                return "sent"

            return call

    remote = _Remote()
    assert publish_campaign(report, remote=remote) == "not_published"
    assert remote.calls == []
    assert report.published is False
