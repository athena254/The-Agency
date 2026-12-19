"""Shared server-side admission for Forge submissions (F04).

This module is the one place that validates a submission before it reaches
the job ledger. It lives in the forge package and never imports the prototype
HTTP layer, so the orchestrator can reuse it.

Rules (preserved exactly from ``ForgeGateway.submit``):

* the effective scope is derived from the real request (title, task, test
  paths, acceptance IDs, contract) and a wire-supplied "docs" can never
  downgrade a derived "code";
* an explicit docs scope contradicts code authorization and is rejected -
  a code request cannot be labeled as documentation;
* code authorization requires an approving owner, nonblank acceptance
  criteria and test paths;
* a caller-supplied contract digest is never trusted verbatim: it is
  recomputed server-side from the server-held repository and owner plus the
  server-derived criteria, and compared in constant time;
* acceptance criteria are derived server-side; caller-supplied IDs cannot
  forge them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from agency.forge.orchestration import derive_intake_scope


class AdmissionError(ValueError):
    """A submission was rejected by server-side validation."""


class Submission(Protocol):
    """The ForgeJobRequest fields admission reads (no HTTP model import)."""

    @property
    def title(self) -> str: ...

    @property
    def task(self) -> str: ...

    @property
    def test_paths(self) -> Sequence[str]: ...

    @property
    def acceptance(self) -> Sequence[str]: ...

    @property
    def authorize_code(self) -> bool: ...

    @property
    def scope(self) -> Any: ...

    def model_dump(self, *, mode: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Admission:
    """What the ledger may record for one validated submission."""

    effective_scope: Literal["docs", "code"]
    criteria: tuple[str, ...]
    contract_digest: str
    acceptance_ids: tuple[str, ...]


_CONTRACT = re.compile(r"[0-9a-fA-F]{64}")


def contract_digest(
    repo: str,
    approving_owner: str,
    criteria: tuple[str, ...],
    payload: Submission,
) -> str:
    """The one server-side contract digest computation (authorize + verify)."""
    return hashlib.sha256(
        json.dumps(
            [repo, approving_owner, criteria, payload.model_dump(mode="json")],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


def admit_submission(
    *,
    repo: str,
    payload: Submission,
    scope: str | None = None,
    approving_owner: str = "",
    contract_sha256: str = "",
    acceptance_ids: Sequence[str] = (),
) -> Admission:
    """Validate one submission; raises ``AdmissionError`` when it must not run."""
    caller_ids = tuple(str(item).strip()[:64] for item in acceptance_ids if str(item).strip())[:16]
    caller_contract = str(contract_sha256 or "").strip()
    if caller_contract and _CONTRACT.fullmatch(caller_contract) is None:
        raise AdmissionError("invalid contract digest format")
    requested_scope = scope if scope is not None else payload.scope
    derived_scope = derive_intake_scope(
        payload.title,
        payload.task,
        test_paths=tuple(payload.test_paths),
        acceptance_ids=caller_ids,
        contract_sha256=caller_contract,
    )
    effective_scope = "code" if derived_scope == "code" else (requested_scope or derived_scope)
    criteria: tuple[str, ...] = ()
    digest = ""
    if payload.authorize_code:
        if caller_contract:
            raise AdmissionError("a contract digest is not supplied with code authorization")
        if requested_scope == "docs" or (
            requested_scope is None and derived_scope != "code" and not payload.test_paths
        ):
            # A code request can never be labeled as documentation.
            raise AdmissionError("code authorization contradicts the docs scope")
        if (
            not approving_owner
            or not payload.acceptance
            or not payload.test_paths
            or not all(item.strip() for item in (*payload.acceptance, *payload.test_paths))
        ):
            raise AdmissionError("code authorization needs owner, acceptance and test paths")
        effective_scope = "code"
        criteria = tuple(f"acceptance-{index}" for index, _ in enumerate(payload.acceptance, 1))
        digest = contract_digest(repo, approving_owner, criteria, payload)
    elif caller_contract:
        # Never trust the caller's digest: recompute and compare in constant time.
        if requested_scope == "docs":
            raise AdmissionError("a contract digest contradicts the docs scope")
        if (
            not approving_owner
            or not payload.acceptance
            or not payload.test_paths
            or not all(item.strip() for item in (*payload.acceptance, *payload.test_paths))
        ):
            raise AdmissionError("a contract digest needs owner, acceptance and test paths")
        effective_scope = "code"
        criteria = tuple(f"acceptance-{index}" for index, _ in enumerate(payload.acceptance, 1))
        expected = contract_digest(repo, approving_owner, criteria, payload)
        if not hmac.compare_digest(caller_contract.lower(), expected):
            raise AdmissionError("contract digest does not match this repo, owner and request")
        digest = expected
    return Admission(
        effective_scope=cast("Literal['docs', 'code']", effective_scope),
        criteria=criteria,
        contract_digest=digest,
        acceptance_ids=caller_ids,
    )
