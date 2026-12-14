"""Forge v2 static security scan (stdlib-only, no subprocess).

Bounded, deterministic scanner over caller-supplied relative paths under an
absolute repository root. Reuses the inspection gate's path-safety discipline
but adds AST-based and regex-based security findings. Read-only: never
executes, imports, shells out, or mutates the repository.

This is a *best-effort* heuristic scanner, not a certified security review.
A ``PASS`` means no HIGH/CRITICAL findings were raised; it never authorizes
merge or deploy on its own.

Adjudicated baseline (FM-2): an optional versioned JSON file suppresses
*blocking* on previously adjudicated findings only. Schema (version 1)::

    {"version": 1, "findings": [{"rule_id": "...", "path": "...",
     "message": "...", "fingerprint": "<64-hex sha256>"}]}

Load it via the ``baseline_path`` argument or the
``AGENCY_FORGE_SECURITY_BASELINE`` environment variable. No baseline
configured means behavior is unchanged. Baselined findings are reported in
``SecurityReport.baselined_findings`` (never dropped); any new finding
blocks exactly as before. A missing/malformed baseline fails closed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.forge.inspection import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PATH_CHARS,
    _has_parent_traversal,
    _is_absolute_input,
    _resolve_root,
    _symlink_or_escape,
)

logger = structlog.get_logger(__name__)

Severity = Literal["low", "medium", "high", "critical"]
ScanGate = Literal["PASS", "FAIL"]

SECURITY_BASELINE_ENV = "AGENCY_FORGE_SECURITY_BASELINE"
_BASELINE_VERSION = 1
_MAX_BASELINE_BYTES = 2_000_000

# Dangerous call names (direct, unqualified).
_DANGEROUS_CALLS: dict[str, tuple[Severity, str]] = {
    "eval": ("critical", "SEC001 eval() executes arbitrary code"),
    "exec": ("critical", "SEC002 exec() executes arbitrary code"),
    "compile": ("high", "SEC003 compile() can feed exec/eval"),
    "__import__": ("high", "SEC004 dynamic import"),
    "os.system": ("critical", "SEC005 shell command execution"),
    "os.popen": ("critical", "SEC006 shell pipe execution"),
    "subprocess.run": ("high", "SEC007 subprocess execution"),
    "subprocess.call": ("high", "SEC008 subprocess execution"),
    "subprocess.check_output": ("high", "SEC009 subprocess execution"),
    "subprocess.Popen": ("high", "SEC010 subprocess execution"),
    "pickle.loads": ("high", "SEC011 unsafe deserialization"),
    "pickle.load": ("high", "SEC012 unsafe deserialization"),
    "yaml.load": ("medium", "SEC013 yaml.load without SafeLoader"),
    "marshal.loads": ("high", "SEC014 unsafe deserialization"),
}

_SUBPROCESS_RULE_IDS = frozenset({"SEC007", "SEC008", "SEC009", "SEC010"})
_TEST_PATH_PARTS = frozenset({"tests", "testing"})

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*=\s*['\"][^'\"]{8,}['\"]"),
        "SEC100 possible hardcoded secret",
    ),
    (re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"), "SEC101 private key material"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "SEC102 AWS access key id"),
    (re.compile(r"ghp_[A-Za-z0-9]{36}"), "SEC103 GitHub personal access token"),
]


class SecurityFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    line: int = Field(ge=1)
    rule_id: str
    severity: Severity
    message: str


class SecurityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    report_id: str = Field(min_length=1)
    created_at: datetime
    root: str
    gate: ScanGate
    findings: tuple[SecurityFinding, ...] = ()
    baselined_findings: tuple[SecurityFinding, ...] = ()
    scanned_files: int = Field(ge=0)
    skipped_files: int = Field(ge=0)
    note: str = Field(default="Heuristic static scan; not a certified security review.")

    @property
    def baselined_count(self) -> int:
        return len(self.baselined_findings)


def _normalize_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _fingerprint_parts(rule_id: str, path: str, message: str) -> str:
    payload = "\x00".join(
        [rule_id.strip(), _normalize_path(path), " ".join(message.split())]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def finding_fingerprint(finding: SecurityFinding) -> str:
    """Stable fingerprint of a finding: rule_id + path + normalized message.

    Line number is deliberately excluded so adjudicated findings do not
    resurrect when code moves. Tradeoff: the message is the scanner's fixed
    rule text (the model carries no source snippet), so rewording the
    offending expression under the same rule in the same file stays
    baselined, while a changed rule/message or a finding in another file
    is new and blocks.
    """
    return _fingerprint_parts(finding.rule_id, finding.path, finding.message)


def _load_baseline(path: Path) -> set[str]:
    """Return baseline fingerprints, raising ValueError on any problem."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("unreadable") from exc
    if len(raw) > _MAX_BASELINE_BYTES:
        raise ValueError("too_large")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_json") from exc
    if not isinstance(doc, dict):
        raise ValueError("invalid_shape")  # noqa: TRY004
    version = doc.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != _BASELINE_VERSION:
        raise ValueError("unsupported_version")
    entries = doc.get("findings")
    if not isinstance(entries, list):
        raise ValueError("invalid_shape")  # noqa: TRY004
    fingerprints: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid_entry")  # noqa: TRY004
        rule_id = entry.get("rule_id")
        entry_path = entry.get("path")
        message = entry.get("message")
        fingerprint = entry.get("fingerprint")
        if not all(
            isinstance(v, str) and v.strip()
            for v in (rule_id, entry_path, message, fingerprint)
        ):
            raise ValueError("invalid_entry")
        assert isinstance(rule_id, str) and isinstance(entry_path, str)
        assert isinstance(message, str) and isinstance(fingerprint, str)
        if fingerprint != _fingerprint_parts(rule_id, entry_path, message):
            raise ValueError("fingerprint_mismatch")
        fingerprints.add(fingerprint)
    return fingerprints


class _ScanResult:
    __slots__ = ("findings", "scanned", "skipped")

    def __init__(self) -> None:
        self.findings: list[SecurityFinding] = []
        self.scanned = 0
        self.skipped = 0


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        parts: list[str] = []
        cur: ast.expr = node.func
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            parts.append(cur.id)
            parts.reverse()
            return ".".join(parts)
    return ""


def _is_test_file(path: str) -> bool:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return False
    basename = parts[-1]
    if basename.startswith("test_") and basename.endswith(".py"):
        return True
    if basename.endswith("_test.py") or basename == "conftest.py":
        return True
    return any(p.lower() in _TEST_PATH_PARTS for p in parts)


def _scan_python(path: str, source: str) -> list[SecurityFinding]:
    findings: list[SecurityFinding] = []
    is_test_file = _is_test_file(path)
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        # Syntax errors are handled by the inspection gate; skip AST rules here.
        return findings
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _DANGEROUS_CALLS:
                sev, msg = _DANGEROUS_CALLS[name]
                rule_id = msg.split()[0]
                if is_test_file and rule_id in _SUBPROCESS_RULE_IDS:
                    continue
                findings.append(
                    SecurityFinding(
                        path=path,
                        line=getattr(node, "lineno", 1) or 1,
                        rule_id=rule_id,
                        severity=sev,
                        message=msg,
                    )
                )
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("pickle", "marshal"):
                    findings.append(
                        SecurityFinding(
                            path=path,
                            line=getattr(node, "lineno", 1) or 1,
                            rule_id="SEC020",
                            severity="medium",
                            message=f"SEC020 import of {alias.name} (review usage)",
                        )
                    )
    # secret patterns (line-based)
    for lineno, line in enumerate(source.splitlines(), start=1):
        for pat, msg in _SECRET_PATTERNS:
            if pat.search(line):
                findings.append(
                    SecurityFinding(
                        path=path,
                        line=lineno,
                        rule_id=msg.split()[0],
                        severity="high",
                        message=msg,
                    )
                )
    return findings


def scan_changes(
    root: str | Path,
    changed_paths: list[str],
    *,
    baseline_path: str | Path | None = None,
) -> SecurityReport:
    real_root = _resolve_root(root)
    if not isinstance(changed_paths, list) or any(not isinstance(p, str) for p in changed_paths):
        raise ValueError("changed_paths must be a list of strings")

    report_id = str(uuid4())
    created_at = datetime.now(UTC)
    result = _ScanResult()

    resolved_baseline: str | Path | None = baseline_path
    if resolved_baseline is None:
        env_value = os.environ.get(SECURITY_BASELINE_ENV, "").strip()
        resolved_baseline = env_value or None
    baseline_fingerprints: set[str] | None = None
    baseline_error: str | None = None
    if resolved_baseline is not None:
        try:
            baseline_fingerprints = _load_baseline(Path(resolved_baseline))
        except ValueError as exc:
            baseline_error = str(exc)

    def _early_note(reason: str) -> str:
        if baseline_error is not None:
            return f"{reason}; baseline_invalid: {baseline_error}"
        return reason

    if len(changed_paths) > MAX_FILES:
        # mirror inspection gate: bounded failure
        return SecurityReport(
            report_id=report_id,
            created_at=created_at,
            root=str(real_root),
            gate="FAIL",
            findings=(),
            scanned_files=0,
            skipped_files=len(changed_paths),
            note=_early_note(f"file count exceeds limit {MAX_FILES}"),
        )

    if not changed_paths:
        return SecurityReport(
            report_id=report_id,
            created_at=created_at,
            root=str(real_root),
            gate="FAIL",
            findings=(),
            scanned_files=0,
            skipped_files=0,
            note=_early_note("empty change set"),
        )

    seen: set[str] = set()
    for raw in changed_paths:
        reason = None
        if len(raw) > MAX_PATH_CHARS or not raw.strip():
            reason = "invalid_path"
        elif _is_absolute_input(raw):
            reason = "absolute_path_not_allowed"
        elif _has_parent_traversal(raw):
            reason = "path_traversal_not_allowed"
        normalized = raw.replace("\\", "/")
        parts = [p for p in normalized.split("/") if p not in ("", ".")]
        if reason is None and (not parts or any(p in (".", "..") for p in parts)):
            reason = "invalid_relative_path"

        key = os.path.normcase("/".join(parts)) if os.name == "nt" else "/".join(parts)
        if key in seen:
            result.skipped += 1
            continue
        if parts:
            seen.add(key)

        if reason is not None:
            result.skipped += 1
            continue

        candidate = real_root.joinpath(*parts)
        escape = _symlink_or_escape(real_root, candidate)
        if escape is not None:
            result.skipped += 1
            continue
        try:
            st = os.lstat(candidate)
        except OSError:
            result.skipped += 1
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
            result.skipped += 1
            continue

        # read bounded
        try:
            with open(candidate, "rb") as fh:
                data = fh.read(MAX_FILE_BYTES + 1)
        except OSError:
            result.skipped += 1
            continue
        if len(data) > MAX_FILE_BYTES:
            result.skipped += 1
            continue

        result.scanned += 1
        display = "/".join(parts)
        if candidate.suffix.lower() == ".py":
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                result.findings.append(
                    SecurityFinding(
                        path=display,
                        line=1,
                        rule_id="SEC030",
                        severity="medium",
                        message="SEC030 non-UTF8 python source (cannot scan)",
                    )
                )
                continue
            result.findings.extend(_scan_python(display, text))
        else:
            # secret patterns only for non-python text-ish files (best effort)
            try:
                text = data.decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                text = ""
            for lineno, line in enumerate(text.splitlines(), start=1):
                for pat, msg in _SECRET_PATTERNS:
                    if pat.search(line):
                        result.findings.append(
                            SecurityFinding(
                                path=display,
                                line=lineno,
                                rule_id=msg.split()[0],
                                severity="high",
                                message=msg,
                            )
                        )

    blocking: list[SecurityFinding] = []
    baselined: list[SecurityFinding] = []
    for finding in result.findings:
        if (
            baseline_fingerprints is not None
            and finding_fingerprint(finding) in baseline_fingerprints
        ):
            baselined.append(finding)
        else:
            blocking.append(finding)

    has_high = any(f.severity in ("high", "critical") for f in blocking)
    gate: ScanGate = "FAIL" if has_high or baseline_error is not None else "PASS"
    note = "Heuristic static scan; not a certified security review."
    if baseline_error is not None:
        note = f"baseline_invalid: {baseline_error}; {note}"
    elif baselined:
        note = f"{note} {len(baselined)} finding(s) adjudicated in baseline (see baselined_findings)."
    logger.info(
        "forge.scanned",
        root=str(real_root),
        scanned=result.scanned,
        findings=len(blocking),
        baselined=len(baselined),
        gate=gate,
    )
    return SecurityReport(
        report_id=report_id,
        created_at=created_at,
        root=str(real_root),
        gate=gate,
        findings=tuple(blocking),
        baselined_findings=tuple(baselined),
        scanned_files=result.scanned,
        skipped_files=result.skipped,
        note=note,
    )
