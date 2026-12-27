"""Forge v2 static security scan (stdlib-only, no subprocess).

Bounded, deterministic scanner over caller-supplied relative paths under an
absolute repository root. Reuses the inspection gate's path-safety discipline
but adds AST-based and regex-based security findings. Read-only: never
executes, imports, shells out, or mutates the repository.

This is a *best-effort* heuristic scanner, not a certified security review.
A ``PASS`` means no HIGH/CRITICAL findings were raised; it never authorizes
merge or deploy on its own.

Adjudicated baseline (FM-2): an optional versioned JSON file suppresses
*blocking* on previously adjudicated findings only. Schema (version 3)::

    {"version": 3, "adjudicated_at": "<ISO-8601>",
     "findings": [{"rule_id": "...", "path": "...",
      "message": "...", "content_sha": "<64-hex sha256 of the whitespace-"
      "normalized source line, or ''>",
      "fingerprint": "<64-hex sha256>",
      "approver": "<named human>", "expires_at": "<ISO-8601>",
      "reason": "<bounded justification>"}]}

Only the exact current version is accepted. Version 1 baselines (which had
no occurrence component, so every occurrence of a rule in a file shared one
fingerprint) and version 2 baselines (no custody fields) are invalidated
fail-closed as ``unsupported_version``; no v1/v2 baseline is committed in
this repo, so the v3 break needs no migration here.

Custody guard (FM-2 v3): the baseline file must live OUTSIDE the scanned
root (resolved symlink-aware) and must not itself be among the changed
paths — a baseline the change under review can rewrite cannot adjudicate
that change. Every entry names a human approver, a bounded reason, and an
expiry at most 90 days after adjudication (expired entries are invalid).
Critical rules (SEC001/SEC002/SEC005/SEC006) are NEVER baselinable: a
fingerprinted critical still blocks and is listed as blocking.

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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.forge.analysis_scope import reuse_analysis
from agency.forge.inspection import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PATH_CHARS,
    _has_parent_traversal,
    _is_absolute_input,
    _is_within,
    _resolve_root,
    _symlink_or_escape,
)

logger = structlog.get_logger(__name__)

Severity = Literal["low", "medium", "high", "critical"]
ScanGate = Literal["PASS", "FAIL"]

SECURITY_BASELINE_ENV = "AGENCY_FORGE_SECURITY_BASELINE"
_BASELINE_VERSION = 3
_MAX_BASELINE_BYTES = 2_000_000
_MAX_BASELINE_ENTRY_WINDOW = timedelta(days=90)
_MAX_APPROVER_CHARS = 120
_MAX_REASON_CHARS = 1000

# Critical rules that are never baselinable, even by owner adjudication:
# SEC001 eval, SEC002 exec, SEC005 os.system, SEC006 os.popen (see
# _DANGEROUS_CALLS below; ids verified against those entries).
_NEVER_BASELINE_RULE_IDS = frozenset({"SEC001", "SEC002", "SEC005", "SEC006"})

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
    # sha256 of the whitespace-normalized matched source line ("" when the
    # line text is unavailable). Defaulted so persisted pre-FM-2 reports
    # without the field still load.
    content_sha: str = ""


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


def _content_sha(line_text: str) -> str:
    normalized = " ".join(line_text.split())
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _line_text_at(lines: list[str], lineno: int) -> str:
    if 1 <= lineno <= len(lines):
        return lines[lineno - 1]
    return ""


def _fingerprint_parts(rule_id: str, path: str, message: str, content_sha: str = "") -> str:
    payload = "\x00".join(
        [rule_id.strip(), _normalize_path(path), " ".join(message.split()), content_sha.strip()]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def finding_fingerprint(finding: SecurityFinding) -> str:
    """Stable fingerprint: rule_id + path + normalized message + content_sha.

    ``content_sha`` is the hash of the matched source line with whitespace
    normalized, so different occurrences of the same rule in one file (e.g.
    ``eval(a)`` vs ``eval(user_input)``) fingerprint differently, while the
    same normalized line moved to another line number (or re-indented)
    still matches. Line number is deliberately excluded so adjudicated
    findings do not resurrect when code moves. Known tradeoff: two
    occurrences with identical normalized line content in the same file
    still share one fingerprint, so baselining one suppresses the other;
    that residual collision is accepted (see FM-2 review notes).
    """
    return _fingerprint_parts(finding.rule_id, finding.path, finding.message, finding.content_sha)


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _baseline_custody_error(path: Path, *, root: Path, changed_paths: list[str]) -> str | None:
    """FM-2 custody guard: the baseline must live outside the scan root and
    outside the change set it adjudicates. Symlink-aware via realpath."""
    normalized_changed = {_normalize_path(p) for p in changed_paths}
    if os.name == "nt":
        normalized_changed |= {os.path.normcase(p) for p in list(normalized_changed)}
    lexical = _normalize_path(str(path))
    lexical_key = os.path.normcase(lexical) if os.name == "nt" else lexical
    if lexical in normalized_changed or lexical_key in normalized_changed:
        return "baseline_in_changed_paths"
    try:
        resolved = Path(os.path.realpath(path))
    except OSError:
        return "unreadable"
    if _is_within(resolved, root) or resolved == root:
        # A baseline under the root is refused even when it is not itself a
        # changed path; when it IS a changed path the lexical check above
        # has already reported the sharper reason.
        return "baseline_under_scan_root"
    return None


def _load_baseline(
    path: Path,
    *,
    root: Path,
    changed_paths: list[str],
    adjudicated_at: datetime,
) -> set[str]:
    """Return baseline fingerprints, raising ValueError on any problem."""
    try:
        st = path.stat()
    except OSError as exc:
        raise ValueError("unreadable") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("unreadable")
    # Size-cap BEFORE reading any content: an oversize file is rejected
    # from stat alone, never loaded into memory.
    if st.st_size > _MAX_BASELINE_BYTES:
        raise ValueError("too_large")
    custody_error = _baseline_custody_error(path, root=root, changed_paths=changed_paths)
    if custody_error is not None:
        raise ValueError(custody_error)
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
    doc_adjudicated_at = _parse_iso(doc.get("adjudicated_at"))
    if doc_adjudicated_at is None:
        raise ValueError("invalid_adjudicated_at")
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
        if "content_sha" not in entry:
            raise ValueError("invalid_entry")
        content_sha = entry.get("content_sha")
        fingerprint = entry.get("fingerprint")
        approver = entry.get("approver")
        reason = entry.get("reason")
        expires_at = _parse_iso(entry.get("expires_at"))
        if not all(
            isinstance(v, str) and v.strip() for v in (rule_id, entry_path, message, fingerprint)
        ):
            raise ValueError("invalid_entry")
        if not isinstance(content_sha, str) or (
            content_sha != ""
            and not (
                len(content_sha) == 64 and all(c in "0123456789abcdefABCDEF" for c in content_sha)
            )
        ):
            raise ValueError("invalid_entry")
        if (
            not isinstance(approver, str)
            or not approver.strip()
            or len(approver.strip()) > _MAX_APPROVER_CHARS
            or not isinstance(reason, str)
            or not reason.strip()
            or len(reason.strip()) > _MAX_REASON_CHARS
            or expires_at is None
        ):
            raise ValueError("invalid_entry")
        if expires_at <= doc_adjudicated_at or expires_at <= adjudicated_at:
            raise ValueError("entry_expired")
        if expires_at - doc_adjudicated_at > _MAX_BASELINE_ENTRY_WINDOW:
            raise ValueError("entry_expiry_beyond_90_days")
        assert isinstance(rule_id, str) and isinstance(entry_path, str)
        assert isinstance(message, str) and isinstance(fingerprint, str)
        if fingerprint != _fingerprint_parts(rule_id, entry_path, message, content_sha):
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
    lines = source.splitlines()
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
                _line = getattr(node, "lineno", 1) or 1
                findings.append(
                    SecurityFinding(
                        path=path,
                        line=_line,
                        rule_id=rule_id,
                        severity=sev,
                        message=msg,
                        content_sha=_content_sha(_line_text_at(lines, _line)),
                    )
                )
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("pickle", "marshal"):
                    _line = getattr(node, "lineno", 1) or 1
                    findings.append(
                        SecurityFinding(
                            path=path,
                            line=_line,
                            rule_id="SEC020",
                            severity="medium",
                            message=f"SEC020 import of {alias.name} (review usage)",
                            content_sha=_content_sha(_line_text_at(lines, _line)),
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
                        content_sha=_content_sha(line),
                    )
                )
    return findings


@reuse_analysis
def _scan_payload(display: str, data: bytes) -> tuple[SecurityFinding, ...]:
    findings: list[SecurityFinding] = []
    if Path(display).suffix.lower() == ".py":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(
                SecurityFinding(
                    path=display,
                    line=1,
                    rule_id="SEC030",
                    severity="medium",
                    message="SEC030 non-UTF8 python source (cannot scan)",
                )
            )
            return tuple(findings)
        findings.extend(_scan_python(display, text))
    else:
        # secret patterns only for non-python text-ish files (best effort)
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            text = ""
        for lineno, line in enumerate(text.splitlines(), start=1):
            for pat, msg in _SECRET_PATTERNS:
                if pat.search(line):
                    findings.append(
                        SecurityFinding(
                            path=display,
                            line=lineno,
                            rule_id=msg.split()[0],
                            severity="high",
                            message=msg,
                            content_sha=_content_sha(line),
                        )
                    )
    return tuple(findings)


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
            baseline_fingerprints = _load_baseline(
                Path(resolved_baseline),
                root=real_root,
                changed_paths=changed_paths,
                adjudicated_at=created_at,
            )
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
        result.findings.extend(_scan_payload(display, data))

    blocking: list[SecurityFinding] = []
    baselined: list[SecurityFinding] = []
    for finding in result.findings:
        # Criticals are never baselinable: matched at match time, so a
        # fingerprinted critical stays blocking and listed as blocking.
        if (
            finding.rule_id not in _NEVER_BASELINE_RULE_IDS
            and baseline_fingerprints is not None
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
        note = (
            f"{note} {len(baselined)} finding(s) adjudicated in baseline (see baselined_findings)."
        )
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
