"""Bounded, deterministic six-phase security audit for Phase 2a.

Orchestrates existing scan tools into a structured, fail-closed report.
Pure Python: no external processes, no dynamic execution, no dynamic imports.
Never executes, imports, or mutates the repository under audit.

A ``PASS`` is a heuristic result with caveats, never a certified security
approval and never an authorization to merge or deploy.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from agency.forge.inspection import _resolve_root
from agency.forge.security_scan import SecurityFinding, SecurityReport, scan_changes

PhaseStatus = Literal["PASS", "FAIL", "SKIP"]
GateStatus = Literal["PASS", "FAIL"]

PHASES: tuple[str, ...] = (
    "recon",
    "coverage_led_hunting",
    "candidate_validation",
    "structured_output",
    "independent_record_verification",
    "neutral_reporting",
)

CAVEATS: tuple[str, ...] = (
    "tests_not_run",
    "security_review_not_run",
    "release_not_authorized",
)

Scanner = Callable[[str | Path, list[str]], SecurityReport]


class AuditPhaseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    phase: str
    status: PhaseStatus
    evidence: tuple[str, ...] = ()
    findings_count: int = 0


class SecurityAuditReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str
    created_at: datetime
    root: str
    gate: GateStatus
    phases: tuple[AuditPhaseResult, ...]
    findings: tuple[SecurityFinding, ...] = ()
    baselined_findings: tuple[SecurityFinding, ...] = ()
    caveats: tuple[str, ...] = CAVEATS


def run_security_audit(
    root: str | Path,
    changed_paths: Sequence[str],
    *,
    scanner: Scanner | None = None,
    max_paths: int = 200,
    max_findings: int = 100,
) -> SecurityAuditReport:
    real_root = _resolve_root(root)
    effective_scanner: Scanner = scanner if scanner is not None else scan_changes

    bounded_paths = list(changed_paths[: max(0, max_paths)])
    evidence: dict[str, tuple[str, ...]] = {phase: (f"phase:{phase}",) for phase in PHASES}
    if len(bounded_paths) < len(changed_paths):
        evidence["recon"] += (f"paths_capped:{len(bounded_paths)}",)
    try:
        scan_report = effective_scanner(real_root, bounded_paths)
    except Exception as exc:  # noqa: BLE001 - a failed scan is never a PASS
        reason = f"scanner_error:{type(exc).__name__}"
        failed = {
            "coverage_led_hunting",
            "candidate_validation",
            "independent_record_verification",
        }
        for phase in failed:
            evidence[phase] += (reason,)
        phases = tuple(
            AuditPhaseResult(
                phase=phase,
                status="FAIL" if phase in failed else "SKIP",
                evidence=evidence[phase],
            )
            for phase in PHASES
        )
        return SecurityAuditReport(
            report_id=str(uuid4()),
            created_at=datetime.now(UTC),
            root=str(real_root),
            gate="FAIL",
            phases=phases,
            findings=(),
            caveats=CAVEATS + (reason,),
        )

    candidates = [f for f in scan_report.findings if f.path.strip() and f.line >= 1]
    findings = tuple(candidates[: max(0, max_findings)])
    if len(findings) < len(candidates):
        evidence["candidate_validation"] += (f"findings_capped:{len(findings)}",)
    evidence["candidate_validation"] += (f"candidates:{len(findings)}",)
    evidence["neutral_reporting"] += ("heuristic_only",)

    baselined = tuple(
        f for f in scan_report.baselined_findings if f.path.strip() and f.line >= 1
    )
    caveats: tuple[str, ...] = CAVEATS
    if baselined:
        evidence["candidate_validation"] += (f"baselined:{len(baselined)}",)
        caveats += (f"baselined_findings:{len(baselined)}",)
    # Fail-closed on the scan's own gate: a FAIL with zero blocking findings
    # (e.g. baseline_invalid on a clean tree) must not re-derive to PASS here.
    scan_gate_failed = scan_report.gate == "FAIL"
    if scan_gate_failed:
        caveats += ("scan_gate_fail",)
        evidence["coverage_led_hunting"] += ("scan_gate:FAIL",)
        if "baseline_invalid" in scan_report.note:
            caveats += ("baseline_invalid",)
            evidence["coverage_led_hunting"] += ("baseline_invalid",)

    gate: GateStatus = (
        "FAIL"
        if scan_gate_failed or any(f.severity in ("high", "critical") for f in findings)
        else "PASS"
    )
    phases = tuple(
        AuditPhaseResult(
            phase=phase,
            status="PASS",
            evidence=evidence[phase],
            findings_count=len(findings)
            if phase in ("candidate_validation", "structured_output")
            else 0,
        )
        for phase in PHASES
    )

    report = SecurityAuditReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root=str(real_root),
        gate=gate,
        phases=phases,
        findings=findings,
        baselined_findings=baselined,
        caveats=caveats,
    )
    restored = SecurityAuditReport.model_validate_json(report.model_dump_json())
    if (
        restored.findings != report.findings
        or restored.baselined_findings != report.baselined_findings
        or restored.phases != report.phases
    ):
        raise RuntimeError("record verification failed: report did not survive round-trip")
    return report
