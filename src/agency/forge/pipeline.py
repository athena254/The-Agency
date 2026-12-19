"""Forge v2 pipeline: compose inspection + security scan + (optional) tests.

Produces a single durable verdict report. Never authorizes merge/deploy on
its own; caveats are preserved and extended.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.inspection import InspectionReport, inspect_changes
from agency.forge.reviewer import ReviewReport, run_review
from agency.forge.security_scan import SecurityReport, scan_changes
from agency.forge.test_runner import TestReport, run_tests

logger = structlog.get_logger(__name__)

CAVEATS = (
    "tests_not_run",
    "security_review_not_run",
    "release_not_authorized",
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
        """Per-required-check status: passed, failed, skipped or not_run."""

        def status(gate: str | None, *, ran: bool) -> str:
            if not ran:
                return "not_run"
            return {"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}.get(
                (gate or "").upper(), "failed"
            )

        return {
            "inspection": status(self.inspection.gate, ran=True),
            "security_scan": status(self.security.gate, ran=True),
            "tests": status(self.tests.gate if self.tests else None, ran=self.tests is not None),
            "review": status(
                self.review.gate if self.review else None, ran=self.review is not None
            ),
        }

    @property
    def missing_evidence(self) -> tuple[str, ...]:
        """Checks that cannot count as evidence: failed, skipped or not run."""
        return tuple(
            name for name, state in self.checks.items() if state in ("failed", "skipped", "not_run")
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
    store: ForgePipelineStore | None = None,
    security_baseline_path: str | Path | None = None,
) -> ForgePipelineReport:
    real_root = Path(root)
    if not real_root.is_absolute():
        raise ValueError("root must be an absolute path")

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
