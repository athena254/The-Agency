"""T11 record reader tests: fixtures, empty, unavailable, denied, pages, scope.

Known fixture fields are asserted exactly; no raw credential and no record
from another profile may ever be returned.
"""

from __future__ import annotations

from agency.ui.records import (
    FakeRecordSource,
    Reader,
    RecordKind,
    RecordState,
)
from agency.ui.session import ProfileRef

ALICE = ProfileRef(owner="alice", workspace="w1")
BOB = ProfileRef(owner="bob", workspace="w1")


def _source() -> FakeRecordSource:
    return FakeRecordSource(
        rows={
            ("alice", "w1", "memory"): [
                {"record_id": "mem-1", "content": "owner prefers UTC", "revision": 3},
                {"record_id": "mem-2", "content": "deploy is Friday", "revision": 1},
                {"record_id": "mem-3", "content": "third item", "revision": 2},
            ],
            ("alice", "w1", "skill"): [
                {
                    "record_id": "sk-1",
                    "version": "1.2.0",
                    "provenance": "local",
                    "lifecycle": "active",
                }
            ],
            ("alice", "w1", "evidence"): [
                {
                    "record_id": "ev-1",
                    "source": "pipeline",
                    "verification_kind": "test",
                    "linked_job": "job-1",
                }
            ],
            ("alice", "w1", "lattice"): [
                {
                    "record_id": "lat-1",
                    "proposal": "add agent",
                    "quorum": "2/3",
                    "expiry": "2026-12-31",
                    "ruling": "pending",
                }
            ],
            ("alice", "w1", "setting"): [
                {"record_id": "cfg-1", "name": "llm_api_key", "value": "sk-live-super-secret"}
            ],
            ("bob", "w1", "memory"): [
                {"record_id": "bob-mem", "content": "bob private", "revision": 1}
            ],
        }
    )


def test_memory_lists_authorized_records_with_revisions() -> None:
    page = Reader(_source(), ALICE).list(RecordKind.MEMORY)
    assert page.state is RecordState.LOADED
    assert page.records[0].fields == {"content": "owner prefers UTC", "revision": "3"}
    assert page.has_more is True  # page size 2 of 3


def test_pagination_walks_without_claiming_a_total() -> None:
    reader = Reader(_source(), ALICE)
    first = reader.list(RecordKind.MEMORY, page=0)
    second = reader.list(RecordKind.MEMORY, page=1)
    assert [r.record_id for r in first.records] == ["mem-1", "mem-2"]
    assert [r.record_id for r in second.records] == ["mem-3"]
    assert first.has_more and not second.has_more


def test_search_is_scoped_and_filtered() -> None:
    page = Reader(_source(), ALICE).search(RecordKind.MEMORY, "Friday")
    assert [r.record_id for r in page.records] == ["mem-2"]


def test_successful_empty_is_a_real_zero() -> None:
    page = Reader(FakeRecordSource(), ALICE).list(RecordKind.MEMORY)
    assert page.state is RecordState.EMPTY
    assert page.count == 0


def test_unavailable_is_not_a_zero() -> None:
    page = Reader(None, ALICE).list(RecordKind.MEMORY)
    assert page.state is RecordState.UNAVAILABLE
    assert page.count is None  # never a misleading zero
    signed_out = Reader(_source(), None).list(RecordKind.MEMORY)
    assert signed_out.state is RecordState.UNAVAILABLE


def test_denied_returns_no_records() -> None:
    source = _source()
    source.denied.add("evidence")
    page = Reader(source, ALICE).list(RecordKind.EVIDENCE)
    assert page.state is RecordState.DENIED
    assert page.records == ()
    assert page.count is None


def test_skill_shows_lifecycle_without_implying_execution() -> None:
    record = Reader(_source(), ALICE).detail(RecordKind.SKILL, "sk-1")
    assert record is not None
    assert record.fields["version"] == "1.2.0"
    assert record.fields["provenance"] == "local"
    assert record.fields["lifecycle"] == "active"
    assert record.fields["execution_permission"] == "not implied by this view"


def test_evidence_links_its_job_and_lattice_collects_no_keys() -> None:
    reader = Reader(_source(), ALICE)
    evidence = reader.detail(RecordKind.EVIDENCE, "ev-1")
    assert evidence is not None
    assert evidence.fields["source"] == "pipeline"
    assert evidence.fields["verification_kind"] == "test"
    assert evidence.fields["linked_job"] == "job-1"
    lattice = reader.detail(RecordKind.LATTICE, "lat-1")
    assert lattice is not None
    assert lattice.fields["proposal"] == "add agent"
    assert lattice.fields["quorum"] == "2/3"
    assert lattice.fields["expiry"] == "2026-12-31"
    assert lattice.fields["ruling"] == "pending"
    assert lattice.fields["signing_keys"] == "not collected"


def test_settings_never_show_a_raw_credential() -> None:
    reader = Reader(_source(), ALICE)
    record = reader.detail(RecordKind.SETTING, "cfg-1")
    assert record is not None
    assert record.fields["value"] == "set"
    assert "sk-live" not in str(record.fields)
    summary = reader.settings_summary()
    assert summary["profile"] == "alice/w1"
    assert "redacted" in summary["config"]
    assert "explicit" in summary["lock"]


def test_cross_profile_isolation() -> None:
    alice_reader = Reader(_source(), ALICE)
    bob_reader = Reader(_source(), BOB)
    assert [r.record_id for r in bob_reader.list(RecordKind.MEMORY).records] == ["bob-mem"]
    assert alice_reader.detail(RecordKind.MEMORY, "bob-mem") is None
    assert bob_reader.detail(RecordKind.MEMORY, "mem-1") is None
    assert all(r.record_id != "bob-mem" for r in alice_reader.list(RecordKind.MEMORY).records)
