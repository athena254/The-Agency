"""Forge v2 pipeline: compose inspection + security scan + (optional) tests.

Produces a single durable verdict report. Never authorizes merge/deploy on
its own; caveats are preserved and extended.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.analysis_scope import analysis_scope
from agency.forge.inspection import MAX_FILES, InspectionReport, inspect_changes
from agency.forge.reviewer import ReviewReport, run_review
from agency.forge.security_scan import SecurityReport, scan_changes
from agency.forge.test_runner import TestReport, run_tests

logger = structlog.get_logger(__name__)

CAVEATS = (
    "tests_not_run",
    "security_review_not_run",
    "release_not_authorized",
)


def _aggregate_inspection(root: str, reports: list[InspectionReport]) -> InspectionReport:
    return InspectionReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=root,
        gate="PASS" if all(report.gate == "PASS" for report in reports) else "FAIL",
        files=tuple(record for report in reports for record in report.files),
        rejected=tuple(record for report in reports for record in report.rejected),
        caveats=tuple(dict.fromkeys(caveat for report in reports for caveat in report.caveats)),
        note=f"Aggregated {len(reports)} inspection chunks; no merge or release authority.",
    )


def _aggregate_security(root: str, reports: list[SecurityReport]) -> SecurityReport:
    return SecurityReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=root,
        gate="PASS" if all(report.gate == "PASS" for report in reports) else "FAIL",
        findings=tuple(finding for report in reports for finding in report.findings),
        baselined_findings=tuple(
            finding for report in reports for finding in report.baselined_findings
        ),
        scanned_files=sum(report.scanned_files for report in reports),
        skipped_files=sum(report.skipped_files for report in reports),
        note=f"Aggregated {len(reports)} security chunks; heuristic only.",
    )


def _aggregate_review(root: str, reports: list[ReviewReport]) -> ReviewReport:
    return ReviewReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=root,
        gate="PASS" if all(report.gate == "PASS" for report in reports) else "FAIL",
        score=min(report.score for report in reports),
        threshold=reports[0].threshold,
        rounds=max(report.rounds for report in reports),
        max_rounds=max(report.max_rounds for report in reports),
        findings=tuple(finding for report in reports for finding in report.findings),
        unresolved_high=sum(report.unresolved_high for report in reports),
        reviewed_sha=reports[0].reviewed_sha,
        delta_base_sha=reports[0].delta_base_sha,
        diff_sha256=hashlib.sha256(
            "".join(report.diff_sha256 for report in reports).encode("ascii")
        ).hexdigest(),
        shadow_score=(
            min(report.shadow_score for report in reports if report.shadow_score is not None)
            if any(report.shadow_score is not None for report in reports)
            else None
        ),
        shadow_gate=("PASS" if all(report.shadow_gate == "PASS" for report in reports) else "FAIL"),
        shadow_findings=tuple(finding for report in reports for finding in report.shadow_findings),
        caveats=tuple(dict.fromkeys(caveat for report in reports for caveat in report.caveats)),
        note=f"Aggregated {len(reports)} review chunks; not a human review.",
    )


PipelineGate = Literal["PASS", "FAIL"]


class ForgePipelineReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    root: str
    gate: PipelineGate
    inspection: InspectionReport
    security: SecurityReport
    tests: TestReport | None = None
    review: ReviewReport | None = None
    caveats: tuple[str, ...] = CAVEATS
    note: str = "Composed Forge pipeline verdict; does not authorize merge or deploy."

    @property
    def checks(self) -> dict[str, str]:
        """Per-check state: passed, failed, skipped, timeout, error,
        no_tests_collected or not_run.

        States come from each report's own gate; a test run that exited 5
        (pytest "no tests collected") is distinguished from a generic failure
        instead of collapsing into ``failed``.
        """

        def status(gate: str | None, *, ran: bool, returncode: int | None = None) -> str:
            if not ran:
                return "not_run"
            normalized = (gate or "").upper()
            if normalized == "FAIL" and returncode == 5:
                return "no_tests_collected"
            return {
                "PASS": "passed",
                "FAIL": "failed",
                "SKIP": "skipped",
                "TIMEOUT": "timeout",
                "ERROR": "error",
            }.get(normalized, "failed")

        tests = self.tests
        return {
            "inspection": status(self.inspection.gate, ran=True),
            "security_scan": status(self.security.gate, ran=True),
            "tests": status(
                tests.gate if tests else None,
                ran=tests is not None,
                returncode=tests.returncode if tests else None,
            ),
            "review": status(
                self.review.gate if self.review else None, ran=self.review is not None
            ),
        }

    @property
    def missing_evidence(self) -> tuple[str, ...]:
        """Checks that cannot count as evidence: anything that is not passed."""
        return tuple(name for name, state in self.checks.items() if state != "passed")


#: Specialist evidence a change may require, keyed by kind.
EVIDENCE_KINDS: tuple[str, ...] = (
    "dependency_origin",
    "license_inventory",
    "performance",
    "resilience",
    "browser",
    "accessibility",
    "device_review",
)
#: References that are a claim, not evidence.
_UNVERIFIED_EVIDENCE_PREFIXES = ("claim:", "documented", "tbd")


class QualificationReport(BaseModel):
    """Boundary decision: every trusted-policy check ran and passed.

    ``limited`` marks an accepted decision whose evidence has bounded scope
    (a heuristic audit is never a full security qualification).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: PipelineGate
    required_checks: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    limited: bool = False
    limitations: tuple[str, ...] = ()
    evidence_recorded: tuple[str, ...] = ()


def qualify_pipeline(
    report: ForgePipelineReport,
    *,
    required_checks: Sequence[str],
    requested_edit: bool = True,
    security_audit: Any = None,
    require_security_audit: bool = False,
    specialist_evidence: Mapping[str, str] | None = None,
    required_evidence: Sequence[str] = (),
) -> QualificationReport:
    """Require every policy check to have run and passed before qualifying.

    This is the delivery boundary, separate from :func:`run_pipeline` so an
    ordinary diagnostic run keeps its lightweight semantics. A required check
    that is missing, skipped, timed out, errored, collected no tests, failed or
    did not run blocks with its exact state. An empty change cannot qualify a
    requested edit even when the pipeline's own gates are trivially green.

    Optional inputs (backward compatible): a ``SecurityAuditReport`` when the
    policy requires one (missing, failed, unresolved findings or incomplete
    phases block; an accepted heuristic audit is ``limited``), and a
    caller-supplied mapping of specialist evidence checked against
    ``required_evidence`` (a bare documentation claim never counts).
    """
    checks = report.checks
    required = tuple(dict.fromkeys(str(name) for name in required_checks))
    blockers: list[str] = []
    for name in required:
        state = checks.get(name)
        if state is None:
            blockers.append(f"{name}: missing")
        elif state != "passed":
            blockers.append(f"{name}: {state}")
    if requested_edit and not report.inspection.files:
        blockers.append("empty change for a requested edit")

    limited = False
    limitations: list[str] = []
    if require_security_audit:
        if security_audit is None:
            blockers.append("security_audit: missing")
        else:
            from agency.forge.security_audit import PHASES

            if security_audit.gate != "PASS":
                blockers.append("security_audit: failed")
            if security_audit.findings:
                blockers.append(
                    f"security_audit: unresolved_findings:{len(security_audit.findings)}"
                )
            completed = {phase.phase: phase.status for phase in security_audit.phases}
            incomplete = [name for name in PHASES if completed.get(name) != "PASS"]
            if incomplete:
                limitations.append("security_audit: incomplete_phases:" + ",".join(incomplete))
                limited = True
            if security_audit.gate == "PASS":
                # Its PASS is heuristic: accepted only as a limited input.
                limitations.append("security_audit: heuristic_pass_limited_scope")
                limited = True

    evidence = {
        str(kind).strip(): str(ref).strip()[:200]
        for kind, ref in (specialist_evidence or {}).items()
        if str(kind).strip()
    }
    recorded: list[str] = []
    for kind in required_evidence:
        ref = evidence.get(str(kind), "")
        if not ref:
            blockers.append(f"specialist_evidence: missing {kind}")
        elif ref.lower().startswith(_UNVERIFIED_EVIDENCE_PREFIXES):
            blockers.append(f"specialist_evidence: unverified claim for {kind}")
        else:
            recorded.append(f"{kind}={ref}")
    for kind, ref in sorted(evidence.items()):
        entry = f"{kind}={ref}"
        if entry not in recorded:
            recorded.append(entry)

    return QualificationReport(
        gate="PASS" if not blockers else "FAIL",
        required_checks=required,
        blockers=tuple(blockers),
        limited=limited,
        limitations=tuple(limitations),
        evidence_recorded=tuple(recorded),
    )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_pipeline_reports (
    report_id  TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    gate       TEXT NOT NULL,
    document   TEXT NOT NULL
);
"""


class ForgePipelineStore:
    def __init__(self, db_path: str | Path = "forge_pipeline.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)

    def save(self, report: ForgePipelineReport) -> str:
        self._conn.execute(
            "INSERT INTO forge_pipeline_reports (report_id, created_at, gate, document) VALUES (?, ?, ?, ?)",
            (
                report.report_id,
                report.created_at.isoformat(),
                report.gate,
                report.model_dump_json(),
            ),
        )
        self._conn.commit()
        return report.report_id

    def load(self, report_id: str) -> ForgePipelineReport | None:
        cursor = self._conn.execute(
            "SELECT document FROM forge_pipeline_reports WHERE report_id = ?", (report_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return ForgePipelineReport.model_validate_json(row[0])

    def list_reports(self) -> list[ForgePipelineReport]:
        rows = self._conn.execute(
            "SELECT document FROM forge_pipeline_reports ORDER BY created_at, report_id"
        ).fetchall()
        return [ForgePipelineReport.model_validate_json(row[0]) for row in rows]

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


@analysis_scope()
def run_pipeline(
    root: str | Path,
    changed_paths: list[str],
    *,
    run_tests_flag: bool = False,
    test_paths: list[str] | None = None,
    test_timeout_s: int = 120,
    run_review_flag: bool = True,
    llm: Any = None,
    shadow_llm: Any = None,
    task: str = "",
    store: ForgePipelineStore | None = None,
    security_baseline_path: str | Path | None = None,
) -> ForgePipelineReport:
    real_root = Path(root)
    if not real_root.is_absolute():
        raise ValueError("root must be an absolute path")

    if len(changed_paths) > MAX_FILES:
        chunks = [
            changed_paths[index : index + MAX_FILES]
            for index in range(0, len(changed_paths), MAX_FILES)
        ]
        reports = [
            run_pipeline(
                real_root,
                chunk,
                run_tests_flag=False,
                run_review_flag=run_review_flag,
                llm=llm,
                shadow_llm=shadow_llm,
                task=task,
                security_baseline_path=security_baseline_path,
            )
            for chunk in chunks
        ]
        inspection = _aggregate_inspection(
            str(real_root), [report.inspection for report in reports]
        )
        security = _aggregate_security(str(real_root), [report.security for report in reports])
        reviews = [report.review for report in reports if report.review is not None]
        aggregated_review = _aggregate_review(str(real_root), reviews) if reviews else None
        aggregated_tests = (
            run_tests(real_root, test_paths or [], timeout_s=test_timeout_s)
            if run_tests_flag
            else None
        )
        aggregated_overall: PipelineGate = "PASS"
        if inspection.gate != "PASS" or security.gate != "PASS":
            aggregated_overall = "FAIL"
        if aggregated_tests is not None and aggregated_tests.gate != "PASS":
            aggregated_overall = "FAIL"
        if aggregated_review is not None and aggregated_review.gate != "PASS":
            aggregated_overall = "FAIL"
        caveats = list(CAVEATS)
        caveats.append(f"aggregated_chunks:{len(chunks)}")
        if aggregated_tests is not None:
            caveats.remove("tests_not_run")
            if aggregated_tests.gate == "SKIP":
                caveats.append("tests_skipped")
        caveats.remove("security_review_not_run")
        aggregated_report = ForgePipelineReport(
            report_id=str(uuid4()),
            created_at=datetime.now(UTC),
            root=str(real_root),
            gate=aggregated_overall,
            inspection=inspection,
            security=security,
            tests=aggregated_tests,
            review=aggregated_review,
            caveats=tuple(caveats),
            note="Aggregated whole-set Forge verdict; does not authorize merge or deploy.",
        )
        if store is not None:
            store.save(aggregated_report)
        return aggregated_report

    inspection = inspect_changes(real_root, changed_paths)
    security = scan_changes(real_root, changed_paths, baseline_path=security_baseline_path)

    tests: TestReport | None = None
    if run_tests_flag:
        tests = run_tests(real_root, test_paths or [], timeout_s=test_timeout_s)

    review: ReviewReport | None = None
    if run_review_flag:
        review = run_review(
            real_root,
            changed_paths,
            use_llm=True,
            llm=llm,
            tests_report=tests,
            shadow_llm=shadow_llm,
            task=task,
        )

    overall: PipelineGate = "PASS"
    if inspection.gate != "PASS":
        overall = "FAIL"
    if security.gate != "PASS":
        overall = "FAIL"
    # A requested test run that was skipped is a skipped mandatory check:
    # it never promotes. Only an executed PASS counts.
    if tests is not None and tests.gate != "PASS":
        overall = "FAIL"
    if review is not None and review.gate != "PASS":
        overall = "FAIL"

    # Update caveats based on what actually ran.
    caveats = list(CAVEATS)
    if tests is not None:
        caveats = [c for c in caveats if c != "tests_not_run"]
        if tests.gate == "SKIP":
            caveats.append("tests_skipped")
    # security scan ran, so drop that caveat
    caveats = [c for c in caveats if c != "security_review_not_run"]

    report = ForgePipelineReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=str(real_root),
        gate=overall,
        inspection=inspection,
        security=security,
        tests=tests,
        review=review,
        caveats=tuple(caveats),
    )
    if store is not None:
        store.save(report)
    logger.info("forge.pipeline", root=str(real_root), gate=overall)
    return report
