"""Bounded, read-only spec gate for Phase 1a.

Pure Python: no shelling out, no dynamic code execution, no dynamic imports.
Never edits the target repository; it only reads spec and holdout paths.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agency.forge.planning import _is_placeholder, _section_body

BoundedStr = Annotated[str, StringConstraints(max_length=200)]
PathStr = Annotated[str, StringConstraints(max_length=500)]

REQUIRED_FILES = ("PRD.md", "challenge.md", "coverage.md", "architecture.md", "tasks.md")
MAX_HELD_OUT = 20
MAX_FILE_BYTES = 1_000_000
MAX_REQUEST_CHARS = 8000
MAX_PRD_ITEMS = 16
_HOLDOUT_RELATIVE = Path(".factory") / "holdout"
_FEATURE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")

#: PRD headings the owner must resolve; aliases tolerate real-world wording.
PRD_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "goals": ("Goals", "Goal"),
    "non_goals": ("Non-goals", "Non goals", "Out of scope"),
    "acceptance": ("Acceptance", "Acceptance criteria"),
    "open_decisions": ("Open questions", "Unresolved decisions", "Decisions"),
}
_PRD_HEADERS: tuple[str, ...] = tuple(
    alias for aliases in PRD_SECTION_ALIASES.values() for alias in aliases
)
_OPEN_DECISION_CLEAR = frozenset(
    {"none", "no", "n/a", "na", "no open questions", "no unresolved decisions"}
)
_PRD_LABELS = {
    "goals": "Goals",
    "non_goals": "Non-goals",
    "acceptance": "Acceptance",
    "open_decisions": "Open questions (unresolved business decisions)",
}


class SpecBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    required_files: dict[str, bool]
    heldout_paths: list[BoundedStr] = Field(default_factory=list, max_length=MAX_HELD_OUT)
    complete: bool
    reasons: list[BoundedStr] = Field(default_factory=list, max_length=MAX_HELD_OUT)


class PrdOwnership(BaseModel):
    """Owner-approved PRD input, parsed read-only.

    ``source_revision`` binds the PRD bytes and the original request, so a
    changed PRD or request is a new revision. ``questions`` are draft
    questions for the owner - never invented answers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    prd_path: PathStr
    original_request: Annotated[str, StringConstraints(max_length=MAX_REQUEST_CHARS)]
    source_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    goals: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    non_goals: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    acceptance: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    open_decisions: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    questions: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS * 2)
    gate: str


def _normalize_headers(text: str, headers: tuple[str, ...]) -> str:
    """Give known headings the ``Name:`` form ``_section_body`` expects."""
    pattern = re.compile(
        rf"^(\s*#*\s*)({'|'.join(re.escape(alias) for alias in headers)})\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    return pattern.sub(lambda match: f"{match.group(1)}{match.group(2)}:", text)


def _normalize_prd_headers(text: str) -> str:
    return _normalize_headers(text, _PRD_HEADERS)


def _prd_items(body: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in body.splitlines():
        candidate = line.strip().lstrip("-*# ").strip()
        if candidate and not _is_placeholder(candidate):
            items.append(candidate[:200])
        if len(items) >= MAX_PRD_ITEMS:
            break
    return tuple(items)


def _first_raw_line(body: str) -> str:
    for line in body.splitlines():
        candidate = line.strip().lstrip("-*# ").strip()
        if candidate:
            return candidate.lower().rstrip(".")
    return ""


def read_prd(
    repo: Path,
    feature: str,
    request: str,
    *,
    spec_root: str = "specs",
) -> PrdOwnership:
    """Parse ``specs/<feature>/PRD.md`` against the original request.

    Read-only: the PRD is never rewritten. Missing or placeholder sections
    produce draft questions naming exactly what is missing; nothing is
    invented. Raises ValueError for a missing/invalid repo, feature, request
    or PRD file.
    """
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if not isinstance(feature, str) or not _FEATURE_RE.fullmatch(feature):
        raise ValueError(f"invalid feature name: {feature!r}")
    if not isinstance(request, str) or not request.strip():
        raise ValueError("original request must be a non-empty string")
    if len(request) > MAX_REQUEST_CHARS:
        raise ValueError(f"original request exceeds {MAX_REQUEST_CHARS} characters")
    prd_path = repo / spec_root / feature / "PRD.md"
    if not prd_path.is_file():
        raise ValueError(f"missing required PRD.md: {prd_path}")
    try:
        raw = prd_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"unreadable PRD.md: {prd_path}: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"oversized PRD.md: {prd_path}")
    text = _normalize_prd_headers(raw.decode("utf-8", errors="replace"))
    revision = hashlib.sha256(raw + b"\0" + request.encode("utf-8")).hexdigest()

    questions: list[str] = []
    parsed: dict[str, tuple[str, ...]] = {}
    for key, aliases in PRD_SECTION_ALIASES.items():
        body = next(
            (found for alias in aliases if (found := _section_body(text, alias, _PRD_HEADERS))),
            "",
        )
        if key == "open_decisions":
            decisions = tuple(
                item
                for item in _prd_items(body)
                if item.lower().rstrip(".") not in _OPEN_DECISION_CLEAR
            )
            parsed[key] = decisions
            first = _first_raw_line(body)
            if not body.strip():
                questions.append(
                    f"PRD.md is missing {_PRD_LABELS[key]}: declare them or write 'none'."
                )
            elif not decisions and first not in _OPEN_DECISION_CLEAR:
                questions.append(
                    f"PRD.md {_PRD_LABELS[key]} is a placeholder ({first!r}): "
                    "the owner must answer it."
                )
            questions.extend(
                f"Owner answer needed for open decision: {decision}" for decision in decisions
            )
            continue
        items = _prd_items(body)
        parsed[key] = items
        if not items:
            questions.append(
                f"PRD.md is missing {_PRD_LABELS[key]} (or it is a placeholder): "
                f"add the owner-approved {_PRD_LABELS[key].lower()}."
            )
    return PrdOwnership(
        feature=feature,
        prd_path=str(prd_path),
        original_request=request,
        source_revision=revision,
        goals=parsed.get("goals", ()),
        non_goals=parsed.get("non_goals", ()),
        acceptance=parsed.get("acceptance", ()),
        open_decisions=parsed.get("open_decisions", ()),
        questions=tuple(questions[: MAX_PRD_ITEMS * 2]),
        gate="PASS" if not questions else "FAIL",
    )


def _file_issue(path: Path, name: str) -> str | None:
    """Return a reason string when ``path`` is not a valid spec file, else None."""
    if not path.is_file():
        return f"missing required file: {name}"
    try:
        size = path.stat().st_size
    except OSError:
        return f"unreadable required file: {name}"
    if size > MAX_FILE_BYTES:
        return f"oversized required file: {name}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"unreadable required file: {name}"
    if not text.strip():
        return f"empty required file: {name}"
    return None


def check_spec_gate(
    repo: Path,
    feature: str,
    *,
    spec_root: str = "specs",
    holdout_root: str | Path | None = None,
) -> SpecBundle:
    """Return a bounded report on whether ``feature`` has a complete spec.

    ``holdout_root`` lets the trusted caller keep the private holdout outside
    the worker-visible checkout; the default keeps the historical
    ``<repo>/.factory/holdout`` discovery.
    """
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if not isinstance(feature, str) or not _FEATURE_RE.fullmatch(feature):
        raise ValueError(f"invalid feature name: {feature!r}")
    spec_dir = repo / spec_root / feature
    issues = {name: _file_issue(spec_dir / name, name) for name in REQUIRED_FILES}
    required_files = {name: issue is None for name, issue in issues.items()}

    heldout_paths: list[str] = []
    holdout_root = Path(holdout_root) if holdout_root is not None else repo / _HOLDOUT_RELATIVE
    if holdout_root.is_dir():
        for path in holdout_root.iterdir():
            if len(heldout_paths) >= MAX_HELD_OUT:
                break
            if path.is_file() and feature in path.name:
                heldout_paths.append(str(path))
        heldout_paths.sort()

    reasons = [issue for issue in issues.values() if issue is not None]
    if not heldout_paths:
        reasons.append("missing holdout test path")
    complete = all(required_files.values()) and bool(heldout_paths)

    return SpecBundle(
        feature=feature,
        required_files=required_files,
        heldout_paths=heldout_paths,
        complete=complete,
        reasons=reasons,
    )


CHALLENGE_BEGIN = "<!-- forge-critic:begin (generated) -->"
CHALLENGE_END = "<!-- forge-critic:end -->"
MAX_CHALLENGE_CHARS = 20_000

_OFFLINE_RE = re.compile(r"\boff[-\s]?line\b", re.IGNORECASE)
_SERVER_RE = re.compile(r"\b(?:server|backend|hosted|cloud|database|api)\b", re.IGNORECASE)
_NEGATED_RE = re.compile(r"\b(?:no|not|never|without|zero|offline|local[- ]only)\b", re.IGNORECASE)


class CriticResult(BaseModel):
    """Independent, deterministic PRD-vs-request critique. Advisory to a human."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assumptions: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    counterexamples: tuple[BoundedStr, ...] = Field(default=(), max_length=MAX_PRD_ITEMS)
    resolution: BoundedStr = ""
    gate: str


class PrdReview(BaseModel):
    """Ownership report + critic + reapproval state for one PRD revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ownership: PrdOwnership
    critic: CriticResult
    challenge_path: PathStr = ""
    reapproval_required: bool = False
    reapproval_reasons: tuple[BoundedStr, ...] = ()
    gate: str


def critique_prd(prd_text: str, request: str) -> CriticResult:
    """Separate critic context: compare the PRD with the original request.

    Pure and model-free. It checks the explicit constraints it knows
    (offline-vs-server today) and returns assumptions, counterexamples and a
    resolution; it never edits either document.
    """
    request_offline = _OFFLINE_RE.search(request) is not None
    server_lines: list[str] = []
    for line in prd_text.splitlines():
        stripped = line.strip().lstrip("-*# ").strip()
        if not stripped or _is_placeholder(stripped):
            continue
        if _SERVER_RE.search(stripped) and _NEGATED_RE.search(stripped) is None:
            server_lines.append(stripped[:200])

    assumptions: list[str] = []
    counterexamples: list[str] = []
    if request_offline:
        assumptions.append("The request requires offline use.")
    if server_lines:
        assumptions.append(f"The PRD names a server dependency: {server_lines[0]!r}")
    if request_offline and server_lines:
        counterexamples.append(
            f"The request requires offline use, but the PRD assumes a server: {server_lines[0]!r}"
        )
    if not assumptions:
        assumptions.append("Checked constraint: offline-vs-server consistency of request and PRD.")
    if counterexamples:
        resolution = (
            "Owner decision required: either keep the server and drop the offline "
            "requirement, or make the server optional and keep the app usable offline. "
            "Do not build until the owner resolves it."
        )
        gate = "FAIL"
    else:
        resolution = "No action required: request and PRD agree on the checked constraints."
        gate = "PASS"
    return CriticResult(
        assumptions=tuple(assumptions[:MAX_PRD_ITEMS]),
        counterexamples=tuple(counterexamples[:MAX_PRD_ITEMS]),
        resolution=resolution[:200],
        gate=gate,
    )


def _merged_challenge(existing: str, block: str) -> str:
    begin = existing.find(CHALLENGE_BEGIN)
    end = existing.find(CHALLENGE_END)
    if begin != -1 and end > begin:
        return (
            existing[:begin]
            + CHALLENGE_BEGIN
            + "\n"
            + block
            + "\n"
            + CHALLENGE_END
            + existing[end + len(CHALLENGE_END) :]
        )
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix:
        prefix += "\n"
    return prefix + CHALLENGE_BEGIN + "\n" + block + "\n" + CHALLENGE_END + "\n"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_challenge(
    repo: Path,
    feature: str,
    *,
    critic: CriticResult,
    request: str,
    source_revision: str,
    reapproval_reasons: tuple[str, ...] = (),
    spec_root: str = "specs",
) -> Path:
    """Write challenge.md with a marked generated block, preserving owner text."""
    path = repo / spec_root / feature / "challenge.md"
    try:
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        existing = ""
    lines = [
        "## Forge critic (generated)",
        f"- source revision: {source_revision}",
        f"- original request: {request[:MAX_REQUEST_CHARS]!r}",
        "",
        "Assumptions:",
        *[f"- {item}" for item in critic.assumptions],
        "",
        "Counterexamples:",
        *([f"- {item}" for item in critic.counterexamples] or ["- none"]),
        "",
        f"Resolution: {critic.resolution}",
        f"Critic gate: {critic.gate}",
    ]
    if reapproval_reasons:
        lines.append(
            f"Reapproval required: {', '.join(reapproval_reasons)} (human decision, not PASS)"
        )
    merged = _merged_challenge(existing, "\n".join(lines))
    if len(merged) > MAX_CHALLENGE_CHARS:
        raise ValueError(
            f"challenge.md would exceed {MAX_CHALLENGE_CHARS} characters; refusing to write"
        )
    _atomic_write(path, merged.encode("utf-8"))
    return path


def review_prd(
    repo: Path,
    feature: str,
    request: str,
    *,
    spec_root: str = "specs",
    approved_revision: str = "",
    high_risk: bool = False,
) -> PrdReview:
    """Ownership + critic + reapproval for one PRD, writing challenge.md.

    A revision mismatch with the approved one, or a high-risk spec, requires a
    human reapproval and never reports PASS. PRD.md is never rewritten.
    """
    ownership = read_prd(repo, feature, request, spec_root=spec_root)
    try:
        prd_text = Path(ownership.prd_path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ValueError(f"unreadable PRD.md: {ownership.prd_path}: {exc}") from exc
    critic = critique_prd(_normalize_prd_headers(prd_text), request)
    reasons: list[str] = []
    if approved_revision and approved_revision != ownership.source_revision:
        reasons.append("prd_revision_changed")
    if high_risk:
        reasons.append("high_risk_spec")
    challenge_path = write_challenge(
        repo,
        feature,
        critic=critic,
        request=request,
        source_revision=ownership.source_revision,
        reapproval_reasons=tuple(reasons),
        spec_root=spec_root,
    )
    gate = "PASS" if ownership.gate == "PASS" and critic.gate == "PASS" and not reasons else "FAIL"
    return PrdReview(
        ownership=ownership,
        critic=critic,
        challenge_path=str(challenge_path),
        reapproval_required=bool(reasons),
        reapproval_reasons=tuple(reasons),
        gate=gate,
    )


ARCH_HEADERS: tuple[str, ...] = (
    "Requirements",
    "Trace",
    "Privacy",
    "Trust boundaries",
    "Abuse cases",
    "Decision rationale",
    "Unresolved trade-offs",
    "Trade-offs",
)
MAX_ARCH_ITEMS = 50
MAX_ARCH_ITEM_CHARS = 200

_ARCH_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "ui_journey": ("ui", "ui journey", "user journey", "journey"),
    "api_contract": ("api", "api contract", "contract", "endpoint"),
    "types": ("type",),
    "modules": ("module",),
    "call_flow": ("call flow", "flow"),
    "storage": ("storage", "data", "database"),
    "error_behavior": ("error", "errors", "error behavior", "error handling"),
    "accessibility": ("accessibility", "a11y"),
    "performance_target": ("performance", "perf", "latency"),
    "reversal": ("reversal", "rollback", "revert"),
}
_ARCH_DIMENSION_ALIASES: dict[str, str] = {
    alias: canon for canon, aliases in _ARCH_DIMENSIONS.items() for alias in aliases
}
_ARCH_DIMENSION_ALIASES.update({canon: canon for canon in _ARCH_DIMENSIONS})
_ARCH_DIMENSION_ALIASES.update({canon.replace("_", " "): canon for canon in _ARCH_DIMENSIONS})

_ARCH_ID_RE = re.compile(r"^([A-Za-z0-9_.-]{1,40})\s*[:\-]\s*(.+)$")
_TRACE_PAIR_RE = re.compile(r"([A-Za-z][A-Za-z _-]*?)\s*=\s*([^;]+)")


class RequirementTrace(BaseModel):
    """One architecture requirement mapped to the dimensions it was traced to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirement_id: BoundedStr
    requirement: BoundedStr
    dimensions: tuple[tuple[BoundedStr, BoundedStr], ...] = ()


class ArchitectureReview(BaseModel):
    """Read-only architecture.md review. Missing trace rows are findings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    architecture_path: PathStr
    requirements: tuple[RequirementTrace, ...] = ()
    privacy: BoundedStr = ""
    trust_boundaries: BoundedStr = ""
    abuse_cases: BoundedStr = ""
    decision_rationale: BoundedStr = ""
    trade_offs: tuple[BoundedStr, ...] = ()
    findings: tuple[BoundedStr, ...] = ()
    gate: str


def _arch_items(body: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in body.splitlines():
        candidate = line.strip().lstrip("-*# ").strip()
        if candidate and not _is_placeholder(candidate):
            items.append(candidate[:MAX_ARCH_ITEM_CHARS])
        if len(items) >= MAX_ARCH_ITEMS:
            break
    return tuple(items)


def _requirement_id(text: str) -> str:
    match = _ARCH_ID_RE.match(text)
    return match.group(1) if match is not None else text[:40]


def _trace_dimensions(body: str) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_key, raw_value in _TRACE_PAIR_RE.findall(body):
        key = re.sub(r"[_\-\s]+", " ", raw_key.strip().lower()).strip()
        canonical = _ARCH_DIMENSION_ALIASES.get(key, "")
        if canonical and canonical not in seen:
            seen.add(canonical)
            pairs.append((canonical, raw_value.strip()[:MAX_ARCH_ITEM_CHARS]))
    return tuple(pairs)


def _section_summary(text: str, name: str) -> str:
    return "; ".join(_arch_items(_section_body(text, name, ARCH_HEADERS)))[:MAX_ARCH_ITEM_CHARS]


def review_architecture(
    repo: Path, feature: str, *, spec_root: str = "specs"
) -> ArchitectureReview:
    """Trace every requirement in architecture.md and name what is missing.

    Read-only: no file is written. Missing/oversized files raise ValueError;
    placeholder content fails the gate. Unresolved trade-offs are recorded,
    never resolved.
    """
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if not isinstance(feature, str) or not _FEATURE_RE.fullmatch(feature):
        raise ValueError(f"invalid feature name: {feature!r}")
    path = repo / spec_root / feature / "architecture.md"
    if not path.is_file():
        raise ValueError(f"missing required architecture.md: {path}")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"unreadable architecture.md: {path}: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"oversized architecture.md: {path}")
    text = _normalize_headers(raw.decode("utf-8", errors="replace"), ARCH_HEADERS)

    trace_rows: dict[str, tuple[tuple[str, str], ...]] = {}
    for row in _arch_items(_section_body(text, "Trace", ARCH_HEADERS)):
        requirement_id = _requirement_id(row).casefold()
        body = row.split(":", 1)[1] if ":" in row else ""
        trace_rows.setdefault(requirement_id, _trace_dimensions(body))

    findings: list[str] = []
    traces: list[RequirementTrace] = []
    seen_ids: set[str] = set()
    for line in _arch_items(_section_body(text, "Requirements", ARCH_HEADERS)):
        requirement_id = _requirement_id(line)
        seen_ids.add(requirement_id.casefold())
        dimensions = trace_rows.get(requirement_id.casefold(), ())
        traces.append(
            RequirementTrace(
                requirement_id=requirement_id,
                requirement=line,
                dimensions=dimensions,
            )
        )
        if not dimensions:
            findings.append(f"untraced requirement: {requirement_id} has no trace dimensions")
    if not traces:
        findings.append("no requirements found in architecture.md")
    for unknown in sorted(set(trace_rows) - seen_ids):
        findings.append(f"trace row names an unknown requirement: {unknown}")

    privacy = _section_summary(text, "Privacy")
    trust = _section_summary(text, "Trust boundaries")
    abuse = _section_summary(text, "Abuse cases")
    rationale = _section_summary(text, "Decision rationale")
    for needle, value in (
        ("privacy", privacy),
        ("trust boundaries", trust),
        ("abuse cases", abuse),
        ("decision rationale", rationale),
    ):
        if not value:
            findings.append(f"missing or placeholder {needle} section in architecture.md")

    trade_offs = _arch_items(_section_body(text, "Unresolved trade-offs", ARCH_HEADERS)) or (
        _arch_items(_section_body(text, "Trade-offs", ARCH_HEADERS))
    )

    return ArchitectureReview(
        feature=feature,
        architecture_path=str(path),
        requirements=tuple(traces),
        privacy=privacy,
        trust_boundaries=trust,
        abuse_cases=abuse,
        decision_rationale=rationale,
        trade_offs=tuple(trade_offs),
        findings=tuple(finding[:MAX_ARCH_ITEM_CHARS] for finding in findings[:MAX_ARCH_ITEMS]),
        gate="PASS" if traces and not findings else "FAIL",
    )


_COVERAGE_LINK_ALIASES: dict[str, str] = {
    "public": "public",
    "public check": "public",
    "public checks": "public",
    "check": "public",
    "checks": "public",
    "test": "public",
    "tests": "public",
    "evaluator": "evaluator",
    "evaluator ref": "evaluator",
    "evaluator reference": "evaluator",
    "independent": "evaluator",
    "holdout": "evaluator",
    "private": "evaluator",
}


class CoverageEntry(BaseModel):
    """One requirement's public checks and independent evaluator references."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirement_id: BoundedStr
    public_checks: tuple[BoundedStr, ...] = ()
    evaluator_refs: tuple[BoundedStr, ...] = ()


class CoverageReport(BaseModel):
    """Coverage.md linkage against the architecture's requirement IDs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    coverage_path: PathStr
    entries: tuple[CoverageEntry, ...] = ()
    uncovered: tuple[BoundedStr, ...] = ()
    findings: tuple[BoundedStr, ...] = ()
    gate: str


class FrozenFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: BoundedStr
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SpecFreeze(BaseModel):
    """Reviewed revision over the five spec files plus the test recipe.

    ``reviewed_revision`` is the owner/B03 approved revision. A mismatch (any
    post-freeze change) fails closed and requires reapproval. Read-only: no
    spec file is ever written.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: BoundedStr
    files: tuple[FrozenFile, ...] = ()
    test_recipe: BoundedStr = ""
    test_recipe_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    reviewed_revision: BoundedStr = ""
    reapproval_required: bool = False
    findings: tuple[BoundedStr, ...] = ()
    gate: str


def _coverage_entries(text: str) -> tuple[CoverageEntry, ...]:
    entries: list[CoverageEntry] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith(("- ", "* ")):
            continue
        match = _ARCH_ID_RE.match(stripped[2:].strip())
        if match is None:
            continue
        links: dict[str, list[str]] = {"public": [], "evaluator": []}
        for raw_key, raw_value in _TRACE_PAIR_RE.findall(match.group(2)):
            key = re.sub(r"[_\-\s]+", " ", raw_key.strip().lower()).strip()
            bucket = _COVERAGE_LINK_ALIASES.get(key)
            if bucket is None:
                continue
            for part in raw_value.split(","):
                value = part.strip()[:200]
                if value and value not in links[bucket]:
                    links[bucket].append(value)
        entries.append(
            CoverageEntry(
                requirement_id=match.group(1),
                public_checks=tuple(links["public"]),
                evaluator_refs=tuple(links["evaluator"]),
            )
        )
    return tuple(entries)


def check_coverage(repo: Path, feature: str, *, spec_root: str = "specs") -> CoverageReport:
    """Link every architecture requirement to a public check and an evaluator.

    Filenames are not coverage: a requirement with no entry (or no evaluator
    reference) fails even when all five spec files exist. Read-only.
    """
    architecture = review_architecture(repo, feature, spec_root=spec_root)
    coverage_path = repo / spec_root / feature / "coverage.md"
    if not coverage_path.is_file():
        raise ValueError(f"missing required coverage.md: {coverage_path}")
    try:
        raw = coverage_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"unreadable coverage.md: {coverage_path}: {exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"oversized coverage.md: {coverage_path}")
    entries = _coverage_entries(raw.decode("utf-8", errors="replace"))

    by_id: dict[str, CoverageEntry] = {}
    findings: list[str] = []
    for entry in entries:
        if entry.requirement_id in by_id:
            findings.append(f"duplicate coverage entry: {entry.requirement_id}")
        by_id.setdefault(entry.requirement_id, entry)

    uncovered: list[str] = []
    for trace in architecture.requirements:
        requirement_id = trace.requirement_id
        linked = by_id.get(requirement_id)
        if linked is None:
            uncovered.append(requirement_id)
            findings.append(f"uncovered requirement: {requirement_id} has no coverage entry")
            continue
        if not linked.public_checks:
            findings.append(f"requirement {requirement_id} has no public check")
        if not linked.evaluator_refs:
            findings.append(f"requirement {requirement_id} has no independent evaluator reference")
    known = {trace.requirement_id for trace in architecture.requirements}
    for unknown in sorted(set(by_id) - known):
        findings.append(f"coverage names an unknown requirement: {unknown}")

    return CoverageReport(
        feature=feature,
        coverage_path=str(coverage_path),
        entries=entries,
        uncovered=tuple(uncovered),
        findings=tuple(finding[:200] for finding in findings),
        gate="PASS" if architecture.requirements and not findings else "FAIL",
    )


def freeze_spec(
    repo: Path,
    feature: str,
    *,
    test_recipe: str = "",
    reviewed_revision: str = "",
    spec_root: str = "specs",
) -> SpecFreeze:
    """Hash the five spec files and the test recipe into one reviewed revision.

    ``reviewed_revision`` is the owner/B03 approved revision: any change after
    the freeze (or a different recipe) makes ``reapproval_required`` true and
    the gate FAIL. Nothing is written.
    """
    if not isinstance(repo, Path) or not repo.is_dir():
        raise ValueError(f"repository path is not a directory: {repo}")
    if not isinstance(feature, str) or not _FEATURE_RE.fullmatch(feature):
        raise ValueError(f"invalid feature name: {feature!r}")
    if len(test_recipe) > MAX_REQUEST_CHARS:
        raise ValueError(f"test recipe exceeds {MAX_REQUEST_CHARS} characters")
    spec_dir = repo / spec_root / feature
    frozen: list[FrozenFile] = []
    for name in REQUIRED_FILES:
        path = spec_dir / name
        if not path.is_file():
            raise ValueError(f"missing required file: {name}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"unreadable required file: {name}") from exc
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"oversized required file: {name}")
        frozen.append(FrozenFile(path=name, sha256=hashlib.sha256(data).hexdigest()))
    recipe_sha = hashlib.sha256(test_recipe.encode("utf-8")).hexdigest()
    canonical = (
        "\n".join(f"{item.path} {item.sha256}" for item in frozen) + f"\nrecipe {recipe_sha}"
    )
    revision = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    findings: list[str] = []
    if reviewed_revision and reviewed_revision != revision:
        findings.append(
            f"spec revision {revision[:12]} differs from reviewed revision "
            f"{reviewed_revision[:12]}: reapproval required"
        )
    return SpecFreeze(
        feature=feature,
        files=tuple(frozen),
        test_recipe=test_recipe,
        test_recipe_sha256=recipe_sha,
        revision=revision,
        reviewed_revision=reviewed_revision,
        reapproval_required=bool(findings),
        findings=tuple(findings),
        gate="PASS" if not findings else "FAIL",
    )


DONE_HEADERS: tuple[str, ...] = (
    "scope",
    "acceptance",
    "journey",
    "user journey",
    "ui journey",
    "repro",
    "reproduction",
    "steps to reproduce",
    "compatibility",
    "migration",
    "backward compatibility",
    "test_plan",
    "repo",
)
_MEASURABLE_RE = re.compile(
    r"\d|==|<=|>=|\b(?:returns?|prints?|exits?|raises?|writes?|creates?|equals?|"
    r"passes?|fails?|contains?|shows?|renders?|within|at most|at least)\b",
    re.IGNORECASE,
)
_UI_RE = re.compile(
    r"\b(?:ui|ux|web ?app|web ?page|website|page|screen|button|form|component|"
    r"frontend|dashboard|tui|layout|css|html)\b",
    re.IGNORECASE,
)
_BUG_RE = re.compile(
    r"\b(?:bug|fix|broken|crash(?:es)?|error|regression|fails?|exception|traceback)\b",
    re.IGNORECASE,
)
_DATA_RE = re.compile(
    r"\b(?:data|schema|migration|database|db|column|table|index|backfill|storage)\b",
    re.IGNORECASE,
)


class DoneCriteria(BaseModel):
    """Exact missing "done" items for one request. Read-only, invents nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    change_kind: str
    missing: tuple[BoundedStr, ...] = ()
    gate: str


def _change_kind(text: str) -> str:
    """One kind per request; bug wins over data wins over ui, else general."""
    if _BUG_RE.search(text):
        return "bug"
    if _DATA_RE.search(text):
        return "data"
    if _UI_RE.search(text):
        return "ui"
    return "general"


def _declared(text: str, aliases: tuple[str, ...]) -> bool:
    for alias in aliases:
        body = _section_body(text, alias, DONE_HEADERS)
        if body and not _is_placeholder(body):
            return True
    return False


def check_done_criteria(request: str) -> DoneCriteria:
    """Return the exact missing items that keep *request* from being "done".

    Always requires a declared ``scope:`` and a measurable ``acceptance:``
    example. A UI task additionally needs a visible user journey, a bug a
    reproduction, and a data change compatibility expectations. Unknown kinds
    still require scope and measurable acceptance. Read-only; nothing is
    invented for a missing item.
    """
    if not isinstance(request, str) or not request.strip():
        raise ValueError("request must be a non-empty string")
    if len(request) > MAX_REQUEST_CHARS:
        raise ValueError(f"request exceeds {MAX_REQUEST_CHARS} characters")
    missing: list[str] = []
    scope = _section_body(request, "scope", DONE_HEADERS)
    if not scope or _is_placeholder(scope):
        missing.append("scope")
    acceptance = _section_body(request, "acceptance", DONE_HEADERS)
    if not acceptance or _is_placeholder(acceptance) or _MEASURABLE_RE.search(acceptance) is None:
        missing.append("measurable acceptance example")
    kind = _change_kind(request)
    if kind == "ui" and not _declared(request, ("journey", "user journey", "ui journey")):
        missing.append("visible user journey")
    elif kind == "bug" and not _declared(request, ("repro", "reproduction", "steps to reproduce")):
        missing.append("reproduction")
    elif kind == "data" and not _declared(
        request, ("compatibility", "migration", "backward compatibility")
    ):
        missing.append("compatibility expectations")
    return DoneCriteria(
        change_kind=kind,
        missing=tuple(missing),
        gate="PASS" if not missing else "FAIL",
    )


def holdout_scenarios(
    bundle: SpecBundle,
    *,
    repo: Path,
    interpreter: str = "",
) -> tuple[dict[str, object], ...]:
    """Map a bundle's heldout paths to bounded, runnable scenario dicts.

    Pure: no execution and no I/O beyond path arithmetic. Commands are
    relative to ``repo`` so a holdout runner can execute them inside its
    isolated copy rather than in the worker's live tree.
    """
    root = Path(repo).resolve()
    exe = interpreter or sys.executable
    scenarios: list[dict[str, object]] = []
    for raw in bundle.heldout_paths[:MAX_HELD_OUT]:
        path = Path(raw)
        try:
            relative = str(path.resolve().relative_to(root))
        except ValueError:
            continue
        scenarios.append({"name": path.stem[:64], "command": (exe, relative)})
    return tuple(scenarios)
