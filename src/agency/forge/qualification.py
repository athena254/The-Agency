"""Read-only qualification scorecard over a frozen case manifest.

Manifest schema (frozen, owner-authored fixture; never worker-writable):
one row per case with ``case_id`` (unique), ``report_id`` (the observed report
bound to the case, unique across cases), ``candidate_sha256`` (the candidate
digest the case was expected to run), ``attempts``, ``worker_gate`` and
``tests_gate``.

A report maps to a candidate digest through its recorded
``candidate_sha256``; an observed row whose digest differs from the manifest's
is rejected. A case is *missing* when no observed row carries its report_id -
it stays in the denominator and is never counted as a success. Each case is
counted once, and the scorecard reuses
:class:`agency.forge.collaboration.QualityMeasurement` (``first_pass_ok``)
instead of duplicating job-state logic. Nothing is executed or written.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from agency.forge.collaboration import QualityMeasurement

MAX_CASES = 1000


class ManifestCase(BaseModel):
    """One frozen manifest row (also the observed-report shape)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1, max_length=128)
    report_id: str = Field(min_length=1, max_length=128)
    candidate_sha256: str = Field(min_length=1, max_length=128)
    attempts: int = Field(default=1, ge=0)
    worker_gate: str = "PASS"
    tests_gate: str = "PASS"


class QualificationScorecard(BaseModel):
    """Immutable read-only scorecard. Never authorizes a release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest_id: str = ""
    cases: int = Field(default=0, ge=0)
    observed: int = Field(default=0, ge=0)
    first_pass: int = Field(default=0, ge=0)
    repaired_success: int = Field(default=0, ge=0)
    autonomous_success: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    first_pass_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    autonomous_success_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_cases: tuple[str, ...] = ()
    gate: str = "PASS"
    caveats: tuple[str, ...] = ("read_only", "not_a_release_authorization")


def build_scorecard(
    manifest: Sequence[ManifestCase],
    observed: Sequence[ManifestCase] | None = None,
    *,
    manifest_id: str = "",
) -> QualificationScorecard:
    """Join a frozen manifest to observed rows and count each case once.

    Raises ValueError (fail closed) on a duplicate case ID, a duplicate manifest
    row, one report ID bound to two cases, a duplicate observed report ID, or an
    observed candidate digest that does not match the manifest's.
    """
    rows = tuple(manifest)
    if not rows:
        raise ValueError("manifest must not be empty")
    if len(rows) > MAX_CASES:
        raise ValueError(f"manifest exceeds {MAX_CASES} cases")
    case_ids: set[str] = set()
    report_ids: set[str] = set()
    for row in rows:
        if row.case_id in case_ids:
            raise ValueError(f"duplicate case id: {row.case_id}")
        case_ids.add(row.case_id)
        if row.report_id in report_ids:
            raise ValueError(f"report id bound to two cases: {row.report_id}")
        report_ids.add(row.report_id)

    seen_reports: set[str] = set()
    by_report: dict[str, ManifestCase] = {}
    for row in observed or ():
        if row.report_id in seen_reports:
            raise ValueError(f"duplicate observed report id: {row.report_id}")
        seen_reports.add(row.report_id)
        by_report[row.report_id] = row

    first_pass = repaired = success = failed = missing = 0
    missing_cases: list[str] = []
    for row in rows:
        found = by_report.get(row.report_id)
        if found is None:
            missing += 1
            missing_cases.append(row.case_id)
            continue
        if found.candidate_sha256 != row.candidate_sha256:
            raise ValueError(f"candidate digest mismatch for case {row.case_id}")
        measurement = QualityMeasurement(
            task_id=row.case_id,
            worker="worker",
            reviewer="reviewer",
            worker_gate=found.worker_gate,
            tests_gate=found.tests_gate,
            base_commit=found.candidate_sha256,
        )
        passed = found.worker_gate == "PASS"
        if passed:
            success += 1
            if measurement.first_pass_ok and found.attempts <= 1:
                first_pass += 1
            else:
                repaired += 1
        else:
            failed += 1
    total = len(rows)
    return QualificationScorecard(
        manifest_id=manifest_id,
        cases=total,
        observed=total - missing,
        first_pass=first_pass,
        repaired_success=repaired,
        autonomous_success=success,
        failed=failed,
        missing=missing,
        first_pass_rate=round(first_pass / total, 6) if total else 0.0,
        autonomous_success_rate=round(success / total, 6) if total else 0.0,
        missing_cases=tuple(missing_cases),
    )


# --------------------------------------------------------------------------- #
# E04: the frozen campaign matrix (the 30-task x 2-round run is live proof)
# --------------------------------------------------------------------------- #
import hashlib
import json
from collections.abc import Callable, Mapping

FAMILIES: tuple[str, ...] = (
    "python_cli",
    "python_api",
    "typescript_ui",
    "javascript_node",
    "go_service",
    "rust_cli",
    "java_service",
    "cpp_native",
    "docs_only",
    "data_change",
)
FAMILY_LANGUAGE: dict[str, str] = {
    "python_cli": "python",
    "python_api": "python",
    "typescript_ui": "typescript",
    "javascript_node": "javascript",
    "go_service": "go",
    "rust_cli": "rust",
    "java_service": "java",
    "cpp_native": "cpp",
    "docs_only": "markdown",
    "data_change": "sql",
}
CASES_PER_FAMILY = 3
MAX_ROUND_CASES = 30


class CampaignCase(BaseModel):
    """One campaign task. It carries no report: the runner returns the gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    family: str = Field(min_length=1, max_length=64)
    case_id: str = Field(min_length=1, max_length=128)
    language: str = Field(min_length=1, max_length=32)
    task: str = Field(min_length=1, max_length=200)


class CampaignMatrix(BaseModel):
    """A frozen round: families x cases. Any change changes its digest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round: int = Field(ge=1, le=2)
    families: tuple[str, ...] = ()
    cases: tuple[CampaignCase, ...] = ()

    def digest(self) -> str:
        canonical = json.dumps(
            [[c.family, c.case_id, c.language, c.task] for c in self.cases],
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def freeze_campaign_matrix(
    round_no: int = 1,
    *,
    families: tuple[str, ...] = FAMILIES,
    cases_per_family: int = CASES_PER_FAMILY,
) -> CampaignMatrix:
    """Freeze one round of the campaign matrix (deterministic, no I/O)."""
    if cases_per_family < 1:
        raise ValueError("cases_per_family must be >= 1")
    cases = tuple(
        CampaignCase(
            family=family,
            case_id=f"r{round_no}-{family}-{index}",
            language=FAMILY_LANGUAGE.get(family, "unknown"),
            task=f"qualify {family} case {index}",
        )
        for family in families
        for index in range(1, cases_per_family + 1)
    )
    if len(cases) > MAX_ROUND_CASES:
        raise ValueError(f"one round has at most {MAX_ROUND_CASES} cases")
    return CampaignMatrix(round=round_no, families=tuple(families), cases=cases)


class CampaignTally(BaseModel):
    """Exact per-language/per-task counts; a failure stays in the denominator."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total: int = Field(default=0, ge=0)
    passed: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    missing: int = Field(default=0, ge=0)
    by_language: dict[str, dict[str, int]] = Field(default_factory=dict)
    by_task: dict[str, str] = Field(default_factory=dict)
    matrix_digest: str = ""

    @property
    def pass_rate(self) -> float:
        return round(self.passed / self.total, 6) if self.total else 0.0


CampaignRunner = Callable[[CampaignCase], str]


def tally_campaign(matrix: CampaignMatrix, observed: Mapping[str, str]) -> CampaignTally:
    """Tally observed gates per case. Missing or errored is never a pass."""
    by_language: dict[str, dict[str, int]] = {}
    by_task: dict[str, str] = {}
    passed = failed = missing = 0
    for case in matrix.cases:
        gate = str(observed.get(case.case_id, "")).strip().upper()
        if not gate or gate in ("ERROR", "TIMEOUT", "SKIP"):
            state = "failed" if gate else "missing"
        elif gate == "PASS":
            state = "passed"
        else:
            state = "failed"
        if state == "passed":
            passed += 1
        elif state == "failed":
            failed += 1
        else:
            missing += 1
        by_task[case.case_id] = state
        bucket = by_language.setdefault(
            case.language, {"total": 0, "passed": 0, "failed": 0, "missing": 0}
        )
        bucket["total"] += 1
        bucket[state] += 1
    return CampaignTally(
        total=len(matrix.cases),
        passed=passed,
        failed=failed,
        missing=missing,
        by_language=by_language,
        by_task=by_task,
        matrix_digest=matrix.digest(),
    )


def run_campaign(matrix: CampaignMatrix, runner: CampaignRunner) -> CampaignTally:
    """Run every case through the injected runner (unit tests never call a model)."""
    observed: dict[str, str] = {}
    for case in matrix.cases:
        try:
            observed[case.case_id] = str(runner(case))
        except Exception:  # noqa: BLE001 - a runner failure is never a pass
            observed[case.case_id] = "ERROR"
    return tally_campaign(matrix, observed)


class CampaignReview(BaseModel):
    """Attestation from an identity separate from the builder."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reviewer_id: str = ""
    verified: bool = False
    attestation: str = ""


def verify_campaign(review: CampaignReview | None, *, builder_id: str) -> tuple[str, ...]:
    """Findings for the independent review of a campaign scorecard."""
    findings: list[str] = []
    if review is None or not review.reviewer_id.strip():
        findings.append("independent_review_missing")
    else:
        if review.reviewer_id.strip().casefold() == str(builder_id).strip().casefold():
            findings.append("builder_is_reviewer")
        if not review.verified:
            findings.append("scorecard_not_verified_against_raw_reports")
    return tuple(findings)


class CampaignReport(BaseModel):
    """Two separate rounds. They are never merged into one number."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    round_1: CampaignTally
    round_2: CampaignTally | None = None
    published: bool = False


def build_campaign_report(
    round_1: CampaignTally, round_2: CampaignTally | None = None
) -> CampaignReport:
    """Keep the rounds separate; round 2 must use new private case IDs."""
    if round_2 is not None:
        overlap = set(round_1.by_task) & set(round_2.by_task)
        if overlap:
            raise ValueError(f"round 2 reuses round 1 case ids: {sorted(overlap)[:4]}")
    return CampaignReport(round_1=round_1, round_2=round_2, published=False)


def publish_campaign(report: CampaignReport, *, remote: object = None) -> str:
    """Nothing is published: the remote, if given, is never called."""
    del report, remote
    return "not_published"
