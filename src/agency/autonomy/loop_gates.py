"""Deterministic gate composition for the autonomous loop (Phase 4).

The loop driver owns the while-loop; this module supplies the default
harness-run gate. :class:`ForgeGateRunner` composes the Forge pipeline
(inspection + security + optional tests + optional heuristic review), an
optional holdout run, and an independent verifier into one frozen
:class:`~agency.autonomy.loop_driver.GateResult`.

Independence: the default :class:`AcceptanceVerifier` re-runs the item's
acceptance tests in a fresh isolated copy, separate from the pipeline's own
test step, so a pipeline bug, stale cache, or bypass cannot mask a failing
acceptance test. A future LLM verifier can implement the same ``Verifier``
protocol (``verify(worktree, item, changed_paths) -> Verdict``) and be
injected with ``ForgeGateRunner(verifier=...)``.

Holdout declaration format: ``item.description`` may contain one or more
lines of the form::

    holdout: <name> :: <shell command>

for example::

    holdout: smoke :: python -c "import sys; sys.exit(0)"

The command string is split with :func:`shlex.split` and executed in an
isolated temporary copy of the worktree by
:func:`agency.forge.holdout.run_holdout`.

This module never authorizes release. A PASS gate is evidence only.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path
from typing import Literal, Protocol

import structlog
from pydantic import BaseModel, ConfigDict

from agency.autonomy.loop_driver import CriterionResult, GateResult, candidate_sha256
from agency.autonomy.loop_state import LoopItem
from agency.forge.holdout import MAX_HOLDOUT_TIMEOUT_S, HoldoutReport, run_holdout
from agency.forge.pipeline import ForgePipelineReport, run_pipeline
from agency.forge.test_runner import MAX_TEST_TIMEOUT_S, TestReport, run_tests

logger = structlog.get_logger(__name__)

_MAX_FEEDBACK_CHARS = 8 * 1024
_MAX_DETAIL_CHARS = 4 * 1024
_HOLDOUT_PREFIX = "holdout:"
_VOLATILE_HEADER_PREFIXES = (
    "platform ",
    "plugins:",
    "cachedir:",
    "rootdir:",
    "configfile:",
)
_DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?s\b")

Gate = Literal["PASS", "FAIL"]


class Verdict(BaseModel):
    """Immutable verifier outcome. Never authorizes release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: Gate
    detail: str = ""
    cost_usd: float = 0.0
    verifier_id: str = ""
    candidate_sha256: str = ""
    criterion_results: tuple[CriterionResult, ...] = ()


class Verifier(Protocol):
    """Independent acceptance check injected into the gate."""

    def verify(self, worktree: Path, item: LoopItem, changed_paths: list[str]) -> Verdict: ...


class NoopVerifier:
    """Always PASS; for tests or explicit opt-out of independent verification."""

    def verify(self, worktree: Path, item: LoopItem, changed_paths: list[str]) -> Verdict:
        return Verdict(gate="PASS", verifier_id="noop")


class AcceptanceVerifier:
    """Default deterministic independent verifier.

    Re-runs each ``item.acceptance`` entry in a fresh isolated copy, separate
    from the pipeline's own test step. Fail-closed: only PASS/SKIP are accepted.
    The verdict binds the candidate bytes via ``candidate_sha256`` and reports
    one bounded result per criterion. Fixtures may be supplied from a root
    *outside* the worktree so a worker cannot edit its own gold data.
    """

    def __init__(
        self,
        *,
        test_timeout_s: int = 120,
        verifier_id: str = "acceptance",
        fixture_root: str | Path | None = None,
    ) -> None:
        if test_timeout_s <= 0 or test_timeout_s > MAX_TEST_TIMEOUT_S:
            raise ValueError(f"test_timeout_s must be in (0, {MAX_TEST_TIMEOUT_S}]")
        self._test_timeout_s = test_timeout_s
        self.verifier_id = verifier_id or "acceptance"
        self._fixture_root = fixture_root

    def verify(self, worktree: Path, item: LoopItem, changed_paths: list[str]) -> Verdict:
        root = Path(worktree)
        sha = candidate_sha256(root, changed_paths)
        fixtures = _fixture_outside_worktree(self._fixture_root, root)
        if not item.acceptance:
            return Verdict(
                gate="PASS",
                detail="no_acceptance_criteria",
                verifier_id=self.verifier_id,
                candidate_sha256=sha,
            )
        results: list[CriterionResult] = []
        for path in item.acceptance:
            report = run_tests(root, [path], timeout_s=self._test_timeout_s, overlay_root=fixtures)
            if report.gate in ("PASS", "SKIP"):
                results.append(
                    CriterionResult(name=path, gate="PASS", detail=f"gate={report.gate}")
                )
            else:
                results.append(
                    CriterionResult(
                        name=path,
                        gate="FAIL",
                        detail=f"gate={report.gate}: " + _summarize_test_output(report),
                    )
                )
        failures = [r for r in results if r.gate == "FAIL"]
        detail = (
            "\n".join(f"{r.name}: {r.detail}" for r in failures)
            if failures
            else f"acceptance gate=PASS ({len(results)} criteria)"
        )
        return Verdict(
            gate="FAIL" if failures else "PASS",
            detail=detail,
            verifier_id=self.verifier_id,
            candidate_sha256=sha,
            criterion_results=tuple(results),
        )


def _fixture_outside_worktree(fixture_root: str | Path | None, root: Path) -> Path | None:
    """Resolve an optional fixture root, refusing one inside the worktree."""
    if fixture_root is None:
        return None
    fixture = Path(fixture_root).resolve()
    work = root.resolve()
    if not fixture.is_dir():
        raise ValueError(f"fixture_root must be an existing directory: {fixture}")
    if fixture == work or work in fixture.parents:
        raise ValueError("fixture_root must be outside the worker-editable worktree")
    return fixture


class ForgeGateRunner:
    """Compose pipeline + holdout + independent verifier into one GateResult."""

    def __init__(
        self,
        *,
        run_tests: bool = True,
        run_review: bool = True,
        run_holdout: bool = True,
        verifier: Verifier | None = None,
        test_timeout_s: int = 120,
        holdout_timeout_s: int = 120,
        fixture_root: str | Path | None = None,
        allow_noop_verifier: bool = False,
    ) -> None:
        if test_timeout_s <= 0 or test_timeout_s > MAX_TEST_TIMEOUT_S:
            raise ValueError(f"test_timeout_s must be in (0, {MAX_TEST_TIMEOUT_S}]")
        if holdout_timeout_s <= 0 or holdout_timeout_s > MAX_HOLDOUT_TIMEOUT_S:
            raise ValueError(f"holdout_timeout_s must be in (0, {MAX_HOLDOUT_TIMEOUT_S}]")
        if isinstance(verifier, NoopVerifier) and not allow_noop_verifier:
            raise ValueError(
                "NoopVerifier is refused at the shipping boundary; "
                "pass allow_noop_verifier=True for local iteration only"
            )
        self.run_tests = run_tests
        self.run_review = run_review
        self.run_holdout = run_holdout
        self.verifier = verifier
        self.test_timeout_s = test_timeout_s
        self.holdout_timeout_s = holdout_timeout_s
        self.fixture_root = fixture_root
        self.allow_noop_verifier = allow_noop_verifier

    def run(self, worktree: Path, item: LoopItem, changed_paths: list[str]) -> GateResult:
        root = Path(worktree)
        fixtures = _fixture_outside_worktree(self.fixture_root, root)
        pipeline = run_pipeline(
            root,
            list(changed_paths),
            run_tests_flag=self.run_tests,
            test_paths=list(item.acceptance) or None,
            test_timeout_s=self.test_timeout_s,
            run_review_flag=self.run_review,
        )

        holdout: HoldoutReport | None = None
        scenarios = _parse_holdout_scenarios(item.description)
        if self.run_holdout and scenarios:
            holdout = run_holdout(
                root, scenarios, timeout_s=self.holdout_timeout_s, overlay_root=fixtures
            )

        verifier = self.verifier or AcceptanceVerifier(
            test_timeout_s=self.test_timeout_s, fixture_root=self.fixture_root
        )
        try:
            verdict = verifier.verify(root, item, list(changed_paths))
        except Exception as exc:  # noqa: BLE001
            logger.warning("loop.gate_verifier_error", error=type(exc).__name__)
            verdict = Verdict(gate="FAIL", detail=f"verifier error: {type(exc).__name__}: {exc}")

        gate: Gate = "PASS"
        if (
            pipeline.gate != "PASS"
            or (holdout is not None and holdout.gate != "PASS")
            or verdict.gate != "PASS"
        ):
            gate = "FAIL"

        feedback = _build_feedback(pipeline, holdout, verdict)
        detail = _normalize_detail(feedback, root)[:_MAX_DETAIL_CHARS]
        signature = (
            "" if gate == "PASS" else hashlib.sha256(detail.encode("utf-8")).hexdigest()[:16]
        )
        reports = (
            (pipeline.report_id,) if holdout is None else (pipeline.report_id, holdout.report_id)
        )
        logger.info("loop.gate", item=item.id, gate=gate, reports=len(reports))
        return GateResult(
            gate=gate,
            feedback=feedback,
            reports=reports,
            error_signature=signature,
            detail=detail,
            cost_usd=verdict.cost_usd,
            verifier_id=verdict.verifier_id,
            candidate_sha256=verdict.candidate_sha256,
            criterion_results=verdict.criterion_results,
        )


def _parse_holdout_scenarios(description: str) -> list[dict[str, str]]:
    scenarios: list[dict[str, str]] = []
    for line in description.splitlines():
        stripped = line.strip()
        if not stripped.lower().startswith(_HOLDOUT_PREFIX):
            continue
        body = stripped[len(_HOLDOUT_PREFIX) :].strip()
        if "::" not in body:
            continue
        name, command = body.split("::", 1)
        name = name.strip()
        command = command.strip()
        if name and command:
            scenarios.append({"name": name, "command": command})
    return scenarios


def _summarize_test_output(report: TestReport) -> str:
    parts = [f"gate={report.gate}"]
    if report.returncode is not None:
        parts.append(f"rc={report.returncode}")
    stderr = (report.stderr or "").strip()
    stdout = (report.stdout or "").strip()
    if stderr:
        parts.append("stderr:\n" + stderr[-4000:])
    if stdout:
        parts.append("stdout:\n" + stdout[-4000:])
    return "\n".join(parts)


def _build_feedback(
    pipeline: ForgePipelineReport,
    holdout: HoldoutReport | None,
    verdict: Verdict,
) -> str:
    parts: list[str] = [f"pipeline gate={pipeline.gate}"]
    if pipeline.caveats:
        parts.append("pipeline caveats: " + ", ".join(pipeline.caveats))
    if pipeline.tests is not None:
        parts.append("pipeline tests " + _summarize_test_output(pipeline.tests))
    if pipeline.review is not None:
        for finding in pipeline.review.findings:
            parts.append(
                f"review {finding.path}:{finding.line} {finding.rule_id}: {finding.message}"
            )
    if holdout is not None:
        parts.append(f"holdout gate={holdout.gate}")
        for scenario in holdout.scenarios:
            if scenario.gate == "PASS":
                continue
            output = (scenario.stderr or "").strip() or (scenario.stdout or "").strip()
            parts.append(
                f"holdout {scenario.name} gate={scenario.gate} rc={scenario.returncode}: {output}"
            )
    if verdict.detail:
        parts.append(f"verifier gate={verdict.gate}: {verdict.detail}")
    else:
        parts.append(f"verifier gate={verdict.gate}")
    return "\n".join(parts)[:_MAX_FEEDBACK_CHARS]


def _normalize_detail(text: str, root: Path) -> str:
    tmp = tempfile.gettempdir()
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.replace(str(root), "<root>").replace(tmp, "<tmp>")
        if line.strip().startswith(_VOLATILE_HEADER_PREFIXES):
            continue
        line = _DURATION_RE.sub("<t>", line).rstrip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


__all__ = [
    "AcceptanceVerifier",
    "CriterionResult",
    "ForgeGateRunner",
    "NoopVerifier",
    "Verdict",
    "Verifier",
]
