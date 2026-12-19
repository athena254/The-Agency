"""F04 admission tests: shared server-side validation, extracted and pure.

The prototype HTTP layer is never imported here; the payload is a small
stand-in with the ForgeJobRequest fields admission reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from agency.forge.admission import (
    Admission,
    AdmissionError,
    admit_submission,
    contract_digest,
)

REPO = "C:/work/repo-a"


@dataclass
class Payload:
    title: str = "Fix the parser"
    task: str = "Repair edge cases in the parser"
    test_paths: list[str] = field(default_factory=lambda: ["tests/test_parser.py"])
    acceptance: list[str] = field(default_factory=lambda: ["parses all fixtures"])
    authorize_code: bool = False
    scope: str | None = None

    def model_dump(self, *, mode: str = "json") -> dict[str, Any]:
        return {
            "title": self.title,
            "task": self.task,
            "test_paths": self.test_paths,
            "acceptance": self.acceptance,
            "authorize_code": self.authorize_code,
            "scope": self.scope,
        }


def _authorized() -> Admission:
    return admit_submission(
        repo=REPO, payload=Payload(authorize_code=True), approving_owner="alice"
    )


def test_code_authorization_derives_scope_and_criteria_server_side() -> None:
    admitted = _authorized()
    assert admitted.effective_scope == "code"
    assert admitted.criteria == ("acceptance-1",)
    assert len(admitted.contract_digest) == 64


def test_wire_docs_scope_cannot_downgrade_derived_code() -> None:
    payload = Payload(title="Change src/agency/api/server.py")
    admitted = admit_submission(repo=REPO, payload=payload, scope="docs")
    assert admitted.effective_scope == "code"


def test_code_request_labeled_as_documentation_is_rejected() -> None:
    with pytest.raises(AdmissionError, match="docs scope"):
        admit_submission(
            repo=REPO, payload=Payload(authorize_code=True), scope="docs", approving_owner="alice"
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"approving_owner": ""},
        {"payload": Payload(authorize_code=True, acceptance=[])},
        {"payload": Payload(authorize_code=True, test_paths=[])},
        {"payload": Payload(authorize_code=True, acceptance=["  "])},
    ],
)
def test_missing_authorization_inputs_are_rejected(kwargs: dict[str, Any]) -> None:
    options: dict[str, Any] = {
        "repo": REPO,
        "payload": Payload(authorize_code=True),
        "approving_owner": "alice",
    }
    options.update(kwargs)
    with pytest.raises(AdmissionError):
        admit_submission(**options)


def test_contract_is_verified_server_side_and_forgeries_are_rejected() -> None:
    payload = Payload()
    criteria = ("acceptance-1",)
    good = contract_digest(REPO, "alice", criteria, payload)
    admitted = admit_submission(
        repo=REPO, payload=payload, approving_owner="alice", contract_sha256=good.upper()
    )
    assert admitted.effective_scope == "code"
    assert admitted.contract_digest == good

    changed_repo = contract_digest("C:/work/repo-b", "alice", criteria, payload)
    with pytest.raises(AdmissionError, match="does not match"):
        admit_submission(
            repo=REPO, payload=payload, approving_owner="alice", contract_sha256=changed_repo
        )
    with pytest.raises(AdmissionError, match="does not match"):
        admit_submission(
            repo=REPO, payload=payload, approving_owner="mallory", contract_sha256=good
        )


def test_forged_criteria_cannot_change_the_verified_digest() -> None:
    payload = Payload()
    good = contract_digest(REPO, "alice", ("acceptance-1",), payload)
    admitted = admit_submission(
        repo=REPO,
        payload=payload,
        approving_owner="alice",
        contract_sha256=good,
        acceptance_ids=("forged-criterion",),
    )
    # The caller's IDs are carried, but the digest check used server-derived ones.
    assert admitted.criteria == ("acceptance-1",)
    assert admitted.acceptance_ids == ("forged-criterion",)


def test_docs_request_stays_docs_without_code_inputs() -> None:
    admitted = admit_submission(
        repo=REPO,
        payload=Payload(
            title="Update README docs", task="Document the parser", test_paths=[], acceptance=[]
        ),
    )
    assert admitted.effective_scope == "docs"
    assert admitted.criteria == () and admitted.contract_digest == ""


def test_malformed_contract_format_is_rejected() -> None:
    with pytest.raises(AdmissionError, match="format"):
        admit_submission(
            repo=REPO, payload=Payload(), approving_owner="alice", contract_sha256="deadbeef"
        )
