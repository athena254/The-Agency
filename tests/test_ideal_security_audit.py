"""Strict-TDD tests for Phase 2a six-phase security audit (security_audit.py)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from agency.forge.security_audit import run_security_audit
from agency.forge.security_scan import SecurityFinding, SecurityReport

PHASES = (
    "recon",
    "coverage_led_hunting",
    "candidate_validation",
    "structured_output",
    "independent_record_verification",
    "neutral_reporting",
)


def _finding(
    path: str = "src/a.py",
    line: int = 1,
    *,
    severity: Literal["low", "medium", "high", "critical"] = "low",
) -> SecurityFinding:
    return SecurityFinding(
        path=path, line=line, rule_id="SEC999", severity=severity, message="test finding"
    )


def _scanner(findings=(), gate="PASS", baselined=(), note="") -> Callable:
    def scan(root, changed_paths):
        return SecurityReport(
            report_id="scan-test",
            created_at=datetime.now(UTC),
            root=str(root),
            gate=gate,
            findings=tuple(findings),
            baselined_findings=tuple(baselined),
            scanned_files=len(changed_paths),
            skipped_files=0,
            note=note or "Heuristic static scan; not a certified security review.",
        )

    return scan


def test_report_has_six_phases_in_order(tmp_path: Path) -> None:
    report = run_security_audit(tmp_path, ["a.py"], scanner=_scanner())

    assert tuple(p.phase for p in report.phases) == PHASES


def test_clean_scan_passes_with_caveats_and_evidence(tmp_path: Path) -> None:
    report = run_security_audit(tmp_path, ["a.py"], scanner=_scanner())

    assert report.gate == "PASS"
    assert "security_review_not_run" in report.caveats
    assert "release_not_authorized" in report.caveats
    assert report.findings == ()
    assert all(p.evidence for p in report.phases)


@pytest.mark.parametrize("severity", ["high", "critical"])
def test_high_or_critical_finding_fails_gate(tmp_path: Path, severity: str) -> None:
    report = run_security_audit(
        tmp_path,
        ["a.py"],
        scanner=_scanner([_finding(severity=severity)]),  # type: ignore[arg-type]
    )

    assert report.gate == "FAIL"
    assert len(report.findings) == 1


def test_candidate_validation_drops_findings_without_a_concrete_path(tmp_path: Path) -> None:
    findings = [
        _finding(path=""),
        _finding(path="   "),
        _finding(path="src/real.py"),
    ]
    report = run_security_audit(tmp_path, ["a.py"], scanner=_scanner(findings))

    assert [f.path for f in report.findings] == ["src/real.py"]


def test_scanner_failure_fails_closed_without_invented_findings(tmp_path: Path) -> None:
    def broken(root, paths):
        raise RuntimeError("scanner crashed")

    report = run_security_audit(tmp_path, ["a.py"], scanner=broken)
    assert report.gate == "FAIL"
    assert report.findings == ()
    assert any("scanner_error" in c for c in report.caveats)
    assert any(p.status == "FAIL" for p in report.phases)


def test_path_and_finding_caps_are_recorded(tmp_path: Path) -> None:
    findings = [_finding(path=f"src/{i}.py") for i in range(5)]
    report = run_security_audit(
        tmp_path,
        [f"f{i}" for i in range(10)],
        scanner=_scanner(findings),
        max_paths=2,
        max_findings=3,
    )
    assert len(report.findings) == 3
    assert any("paths_capped" in e for e in report.phases[0].evidence)
    assert any("findings_capped" in e for e in report.phases[2].evidence)


def test_scan_gate_fail_with_zero_blocking_findings_fails_audit(tmp_path: Path) -> None:
    # baseline_invalid on a clean tree: scan gate FAIL, no blocking findings.
    report = run_security_audit(
        tmp_path,
        ["a.py"],
        scanner=_scanner(gate="FAIL", note="baseline_invalid: invalid_json; heuristic"),
    )

    assert report.gate == "FAIL"
    assert report.findings == ()
    assert any("baseline_invalid" in c for c in report.caveats)


def test_baselined_findings_are_surfaced_in_audit_output(tmp_path: Path) -> None:
    baselined = _finding(severity="critical")
    report = run_security_audit(
        tmp_path,
        ["a.py"],
        scanner=_scanner(baselined=[baselined]),
    )

    assert report.gate == "PASS"
    assert report.baselined_findings == (baselined,)
    assert any("baselined_findings" in c for c in report.caveats)


def test_malformed_baseline_env_fails_real_audit_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.forge.security_scan import SECURITY_BASELINE_ENV

    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text("not json", encoding="utf-8")
    monkeypatch.setenv(SECURITY_BASELINE_ENV, str(baseline))

    report = run_security_audit(tmp_path, ["ok.py"])

    assert report.gate == "FAIL"
    assert report.findings == ()
    assert any("baseline_invalid" in c for c in report.caveats)


def test_audit_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/security_audit.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


# --------------------------------------------------------------------------- #
# X14: the trusted delivery decision consumes the audit report
# --------------------------------------------------------------------------- #
def _green_pipeline_report(tmp_path):
    from tests.test_forge_pipeline import _pipeline_report

    return _pipeline_report(tmp_path, None).model_copy(update={"gate": "PASS"})


def _audit(gate="PASS", *, findings=(), phases=None):
    from datetime import UTC, datetime

    from agency.forge.security_audit import PHASES, AuditPhaseResult, SecurityAuditReport

    return SecurityAuditReport(
        report_id="audit-1",
        created_at=datetime.now(UTC),
        root=".",
        gate=gate,
        phases=(
            tuple(phases)
            if phases is not None
            else tuple(AuditPhaseResult(phase=phase, status="PASS") for phase in PHASES)
        ),
        findings=tuple(findings),
    )


def _sec_finding():
    from agency.forge.security_scan import SecurityFinding

    return SecurityFinding(path="x.py", line=1, rule_id="SEC001", severity="high", message="eval")


def test_qualification_consumes_the_security_audit(tmp_path) -> None:
    from agency.forge.pipeline import qualify_pipeline

    green = _green_pipeline_report(tmp_path)
    checks = ("inspection", "security_scan")

    missing = qualify_pipeline(
        green, required_checks=checks, requested_edit=False, require_security_audit=True
    )
    assert missing.gate == "FAIL"
    assert "security_audit: missing" in missing.blockers

    failed = qualify_pipeline(
        green,
        required_checks=checks,
        requested_edit=False,
        require_security_audit=True,
        security_audit=_audit("FAIL"),
    )
    assert "security_audit: failed" in failed.blockers

    unresolved = qualify_pipeline(
        green,
        required_checks=checks,
        requested_edit=False,
        require_security_audit=True,
        security_audit=_audit(findings=(_sec_finding(),)),
    )
    assert any(b.startswith("security_audit: unresolved_findings") for b in unresolved.blockers)

    heuristic = qualify_pipeline(
        green,
        required_checks=checks,
        requested_edit=False,
        require_security_audit=True,
        security_audit=_audit(),
    )
    assert heuristic.gate == "PASS"
    assert heuristic.limited is True
    assert "security_audit: heuristic_pass_limited_scope" in heuristic.limitations


def test_qualification_limits_an_incomplete_audit(tmp_path) -> None:
    from agency.forge.pipeline import qualify_pipeline
    from agency.forge.security_audit import AuditPhaseResult

    green = _green_pipeline_report(tmp_path)
    report = qualify_pipeline(
        green,
        required_checks=("inspection",),
        requested_edit=False,
        require_security_audit=True,
        security_audit=_audit(phases=(AuditPhaseResult(phase="recon", status="SKIP"),)),
    )
    assert report.gate == "PASS"
    assert report.limited is True
    assert any("incomplete_phases" in limitation for limitation in report.limitations)


def test_specialist_evidence_matrix(tmp_path) -> None:
    from agency.forge.pipeline import qualify_pipeline

    green = _green_pipeline_report(tmp_path)
    required = ("dependency_origin", "license_inventory", "browser", "accessibility")

    missing = qualify_pipeline(
        green,
        required_checks=("inspection",),
        requested_edit=False,
        specialist_evidence={"browser": "playwright-report-1"},
        required_evidence=required,
    )
    assert missing.gate == "FAIL"
    assert "specialist_evidence: missing dependency_origin" in missing.blockers

    claim = qualify_pipeline(
        green,
        required_checks=("inspection",),
        requested_edit=False,
        specialist_evidence={
            "dependency_origin": "pip-audit-1",
            "license_inventory": "sbom-1",
            "browser": "playwright-1",
            "accessibility": "documented",
        },
        required_evidence=required,
    )
    assert claim.gate == "FAIL"
    assert "specialist_evidence: unverified claim for accessibility" in claim.blockers

    complete = qualify_pipeline(
        green,
        required_checks=("inspection",),
        requested_edit=False,
        specialist_evidence={
            "dependency_origin": "pip-audit-1",
            "license_inventory": "sbom-1",
            "browser": "playwright-1",
            "accessibility": "axe-1",
            "performance": "k6-1",
        },
        required_evidence=required,
    )
    assert complete.gate == "PASS"
    assert len(complete.evidence_recorded) == 5  # consolidation records every kind
