"""Focused tests for bounded, capture-only CI/gate-failure ingestion."""

from __future__ import annotations

import json

import pytest

from agency.forge.ci_feedback import (
    MAX_EVENTS,
    ApprovalError,
    CandidateJob,
    authorize_candidate,
    ingest_ci_failures,
    is_valid_approver,
    parse_ci_failures,
    redact_secrets,
)


def _candidate() -> CandidateJob:
    return ingest_ci_failures(
        [{"gate": "FAIL", "task_id": "t1", "detail": "bad gate", "source": "pytest"}]
    ).candidates[0]


def test_parse_json_failures_are_bounded_and_keyed() -> None:
    payload = [
        {"gate": "FAIL", "task_id": "t1", "detail": "bad gate", "source": "review"},
        {
            "gate": "ERROR",
            "job_id": "t2",
            "message": "tests broke",
            "test_paths": ["tests/test_a.py", "tests/test_b.py"],
        },
        {"gate": "PASS", "task_id": "t3"},
    ]
    events = parse_ci_failures(payload)
    assert [event.task_id for event in events] == ["t1", "t2"]
    assert [event.gate for event in events] == ["FAIL", "ERROR"]
    assert events[1].test_paths == ("tests/test_a.py", "tests/test_b.py")
    assert len({event.key for event in events}) == 2
    assert all(event.key for event in events)


def test_parse_nested_json_plain_text_and_bytes() -> None:
    nested = ingest_ci_failures(
        {"failures": [{"conclusion": "failure", "name": "lint", "output": "E501"}]}
    )
    assert nested.failures == 1
    assert nested.candidates[0].task_id == "lint"

    text = "FAILED tests/test_x.py - AssertionError\nPASS all good\nERROR boom"
    events = parse_ci_failures(text)
    assert [event.gate for event in events] == ["FAIL", "ERROR"]
    assert "AssertionError" in events[0].detail

    raw = json.dumps([{"gate": "FAIL", "task_id": "t2"}]).encode("utf-8")
    assert ingest_ci_failures(raw).failures == 1


def test_boolean_failure_flags_are_ingested() -> None:
    report = ingest_ci_failures([{"name": "check", "success": False, "ok": False}])
    assert report.failures == 1
    assert report.candidates[0].task_id == "check"


def test_deduplication_and_stable_keys_across_runs() -> None:
    payload = {
        "failures": [
            {"task_id": "t1", "gate": "FAIL", "detail": "same failure"},
            {"task_id": "t1", "gate": "FAIL", "detail": "same failure"},
        ]
    }
    first = ingest_ci_failures(payload)
    assert first.failures == 2
    assert len(first.candidates) == 1
    assert first.duplicates == 1

    second = ingest_ci_failures(payload, seen_keys=first.keys)
    assert second.failures == 2
    assert second.candidates == ()
    assert second.duplicates == 2

    again = ingest_ci_failures(payload)
    assert again.keys == first.keys


def test_candidate_jobs_carry_title_task_role_and_test_paths() -> None:
    candidate = ingest_ci_failures(
        {
            "failures": [
                {
                    "task_id": "t1",
                    "gate": "FAIL",
                    "detail": "boom",
                    "source": "pytest",
                    "test_paths": ["tests/test_a.py"],
                }
            ]
        },
        role="fixer",
    ).candidates[0]
    assert candidate.title
    assert "pytest" in candidate.task
    assert candidate.role == "fixer"
    assert candidate.test_paths == ("tests/test_a.py",)
    assert candidate.key


@pytest.mark.parametrize(
    "approver",
    ["", "   ", "auto", "ci", "agent", "forge", "human", "n/a", "test", "a=b", "1234"],
)
def test_generic_or_blank_approver_is_rejected(approver: str) -> None:
    assert not is_valid_approver(approver)
    with pytest.raises(ApprovalError, match="approver"):
        authorize_candidate(_candidate(), approved_by=approver)


def test_named_approver_produces_capture_only_proposal() -> None:
    proposal = authorize_candidate(_candidate(), approved_by="Alice Smith")
    assert proposal.approved_by == "Alice Smith"
    assert proposal.candidate_key == _candidate().key
    assert "no_auto_dispatch" in proposal.caveats
    assert "no_auto_merge" in proposal.caveats
    assert "no_push" in proposal.caveats


def test_ingestion_and_authorization_never_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agency.forge import orchestration

    def _no_dispatch(*args: object, **kwargs: object) -> object:
        raise AssertionError("a job was dispatched")

    monkeypatch.setattr(orchestration.BlacksmithOps, "submit", _no_dispatch)
    report = ingest_ci_failures([{"gate": "FAIL", "task_id": "t1"}])
    authorize_candidate(report.candidates[0], approved_by="alice")


def test_secrets_are_never_copied_into_output() -> None:
    payload = [
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": 'api_key = "supersecretvalue123" and token: abcdefghijklmno',
            "test_paths": ["tests/test_a.py?key=supersecretvalue123"],
        }
    ]
    report = ingest_ci_failures(payload)
    blob = report.model_dump_json()
    assert "supersecretvalue123" not in blob
    assert "abcdefghijklmno" not in blob
    assert "[REDACTED_SECRET]" in blob

    proposal = authorize_candidate(report.candidates[0], approved_by="alice")
    assert "supersecretvalue123" not in proposal.model_dump_json()
    assert "abcdefghijklmno" not in proposal.model_dump_json()
    assert "supersecretvalue123" not in redact_secrets("api_key=supersecretvalue123")


def test_ingestion_is_bounded() -> None:
    payload = [
        {"gate": "FAIL", "task_id": f"t{i}", "detail": "x" * 5000} for i in range(MAX_EVENTS + 50)
    ]
    report = ingest_ci_failures(payload)
    assert len(report.candidates) == MAX_EVENTS
    assert all(len(candidate.task) <= 2000 for candidate in report.candidates)


def test_invalid_payload_type_is_rejected() -> None:
    with pytest.raises(TypeError, match="payload"):
        ingest_ci_failures(123)  # type: ignore[arg-type]


def test_metadata_fields_are_defaulted_on_event_and_candidate() -> None:
    event = parse_ci_failures([{"gate": "FAIL", "task_id": "t1"}])[0]
    assert event.source_id == ""
    assert event.deployment_revision == ""
    assert event.timestamp == ""
    assert event.severity == ""

    candidate = ingest_ci_failures([{"gate": "FAIL", "task_id": "t1"}]).candidates[0]
    assert candidate.source_id == ""
    assert candidate.deployment_revision == ""
    assert candidate.timestamp == ""
    assert candidate.severity == ""
    assert candidate.release == ""
    assert candidate.owner == ""


def test_payload_metadata_threads_into_events_and_candidates() -> None:
    record = {
        "gate": "FAIL",
        "task_id": "t1",
        "detail": "bad gate",
        "source": "pytest",
        "source_id": "ci-run-42",
        "deployment_revision": "rev-abc123",
        "timestamp": "2026-12-21T10:00:00+00:00",
        "severity": "high",
    }
    plain = {"gate": "FAIL", "task_id": "t1", "detail": "bad gate", "source": "pytest"}
    event = parse_ci_failures([record])[0]
    assert event.source_id == "ci-run-42"
    assert event.deployment_revision == "rev-abc123"
    assert event.timestamp == "2026-12-21T10:00:00+00:00"
    assert event.severity == "high"
    # metadata is never a correlation key input
    assert event.key == parse_ci_failures([plain])[0].key

    candidate = ingest_ci_failures([record]).candidates[0]
    assert candidate.source_id == "ci-run-42"
    assert candidate.deployment_revision == "rev-abc123"
    assert candidate.timestamp == "2026-12-21T10:00:00+00:00"
    assert candidate.severity == "high"

    redacted = parse_ci_failures([{**record, "source_id": "ghp_" + "a" * 36}])[0]
    assert redacted.source_id == "[REDACTED_GH_TOKEN]"


def test_stale_or_untrusted_input_is_rejected_only_when_policy_is_opted_in() -> None:
    from datetime import UTC, datetime

    from agency.forge.ci_feedback import IngestPolicy

    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    payload = [
        {
            "gate": "FAIL",
            "task_id": "fresh",
            "source": "pytest",
            "source_id": "s1",
            "timestamp": "2026-12-21T11:00:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "stale",
            "source": "pytest",
            "source_id": "s2",
            "timestamp": "2026-12-01T00:00:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "untrusted",
            "source": "mystery-feed",
            "source_id": "s3",
            "timestamp": "2026-12-21T11:30:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "bad-clock",
            "source": "pytest",
            "source_id": "s4",
            "timestamp": "yesterday-ish",
        },
    ]
    legacy = ingest_ci_failures(payload)
    assert len(legacy.candidates) == 4
    assert legacy.rejected == ()

    policy = IngestPolicy(max_age_seconds=3600, trusted_sources=frozenset({"pytest"}), now=now)
    report = ingest_ci_failures(payload, policy=policy)
    assert [candidate.task_id for candidate in report.candidates] == ["fresh"]
    assert report.failures == 4
    assert report.duplicates == 0
    assert {rejection.source_id: rejection.reason for rejection in report.rejected} == {
        "s2": "stale_timestamp",
        "s3": "untrusted_source",
        "s4": "invalid_timestamp",
    }


def test_duplicate_events_produce_one_ranked_candidate() -> None:
    payload = [
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": "same",
            "source": "pytest",
            "severity": "low",
            "timestamp": "2026-12-21T10:00:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": "same",
            "source": "pytest",
            "severity": "critical",
            "timestamp": "2026-12-21T11:00:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "t1",
            "detail": "same",
            "source": "pytest",
            "severity": "low",
            "timestamp": "2026-12-21T12:00:00+00:00",
        },
    ]
    report = ingest_ci_failures(payload)
    assert len(report.candidates) == 1
    assert report.candidates[0].severity == "critical"
    assert report.duplicates == 2

    tie = [
        {
            "gate": "ERROR",
            "task_id": "t2",
            "detail": "x",
            "severity": "high",
            "timestamp": "2026-12-21T12:00:00+00:00",
            "source_id": "late",
        },
        {
            "gate": "ERROR",
            "task_id": "t2",
            "detail": "x",
            "severity": "high",
            "timestamp": "2026-12-21T08:00:00+00:00",
            "source_id": "early",
        },
    ]
    assert ingest_ci_failures(tie).candidates[0].source_id == "early"


def test_candidates_are_ranked_but_defaults_keep_input_order() -> None:
    payload = [
        {
            "gate": "FAIL",
            "task_id": "low",
            "detail": "d1",
            "severity": "low",
            "timestamp": "2026-12-21T09:00:00+00:00",
        },
        {
            "gate": "FAIL",
            "task_id": "high",
            "detail": "d2",
            "severity": "critical",
            "timestamp": "2026-12-21T10:00:00+00:00",
        },
    ]
    assert [candidate.task_id for candidate in ingest_ci_failures(payload).candidates] == [
        "high",
        "low",
    ]

    plain = [{"gate": "FAIL", "task_id": "first"}, {"gate": "FAIL", "task_id": "second"}]
    assert [candidate.task_id for candidate in ingest_ci_failures(plain).candidates] == [
        "first",
        "second",
    ]


def test_severe_incident_assesses_escalation_first_and_preserves_the_record() -> None:
    from datetime import UTC, datetime

    from agency.forge.ci_feedback import MONITORING_UNPROVEN, IncidentRecord, plan_incident

    candidate = ingest_ci_failures(
        [
            {
                "gate": "FAIL",
                "task_id": "t1",
                "severity": "critical",
                "timestamp": "2026-12-20T00:00:00+00:00",
            }
        ]
    ).candidates[0]
    record = plan_incident(
        candidate,
        timeline=["detected", "paged on-call", "mitigated"],
        mitigation="rolled back to the previous revision",
        restoration_check="smoke suite passed on the restored revision",
        postmortem="docs/postmortems/2026-12-21.md",
        now=datetime(2026, 12, 22, tzinfo=UTC),
    )
    assert record.timeline[0].startswith("escalation:")
    assert record.timeline[1:] == ("detected", "paged on-call", "mitigated")
    assert record.escalation.should_escalate is True  # two days > the one-day SLA
    assert record.mitigation == "rolled back to the previous revision"
    assert record.restoration_check == "smoke suite passed on the restored revision"
    assert record.postmortem == "docs/postmortems/2026-12-21.md"
    assert "no_customer_communication" in record.caveats
    assert record.monitoring == MONITORING_UNPROVEN

    proven = plan_incident(candidate, delivery_evidence="alert delivered to #incidents at 10:05Z")
    assert proven.monitoring.startswith("observed_delivery:")
    assert "alert delivered" in proven.monitoring

    with pytest.raises(ValueError, match="severe"):
        plan_incident(ingest_ci_failures([{"gate": "FAIL", "task_id": "t2"}]).candidates[0])

    for name in IncidentRecord.model_fields:
        assert not any(
            token in name for token in ("customer", "notify", "message", "email", "recipient")
        )


def test_feedback_module_has_no_customer_communication_path() -> None:
    from pathlib import Path

    from agency.forge import ci_feedback

    source = Path(ci_feedback.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "smtplib",
        "sendmail",
        "send_email",
        "notify_customer",
        "customer_notified",
        "requests.post",
        "requests.get",
        "httpx.",
        "urllib.request",
        "import subprocess",
        "socket.",
        "webhook_url",
    ):
        assert forbidden not in source


def test_release_and_owner_link_from_payload_to_candidate() -> None:
    record = {
        "gate": "FAIL",
        "task_id": "t1",
        "detail": "bad gate",
        "source": "pytest",
        "release": "v1.2.3",
        "owner": "Alice Example",
    }
    plain = {"gate": "FAIL", "task_id": "t1", "detail": "bad gate", "source": "pytest"}
    candidate = ingest_ci_failures([record]).candidates[0]
    assert candidate.release == "v1.2.3"
    assert candidate.owner == "Alice Example"
    assert candidate.key == ingest_ci_failures([plain]).candidates[0].key

    redacted = ingest_ci_failures([{**record, "owner": "token=abcdefghijklmno"}]).candidates[0]
    assert "abcdefghijklmno" not in redacted.owner
