"""Path-based mandatory human gates, enforced through approval records.

A named human is always required before a consequential change is accepted.
This module only names which gates apply; it never approves anything.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from agency.forge.protected_paths import _normalize as _normalize_segments

_GATE_MARKERS = {
    "auth": ("auth", "login", "session", "token", "credential"),
    "crypto": ("crypto", "cipher", "keyring", "signature"),
    "payments": ("payment", "billing", "invoice", "checkout"),
    "permissions": ("permission", "acl", "authorization", "role"),
    "vendor_spend": ("vendor", "billing", "invoice", "spend"),
    "legal_safety": ("legal", "compliance", "safety"),
    "factory_guardrails": ("gates/", "guardrail", "approval", "policy", ".github/workflows"),
}

MAX_PATHS = 256
MAX_BATCH = 256

#: Operation content (declared diff intent) is classified separately from the
#: filename, so a sensitive operation in an innocuous file is still gated.
_OPERATION_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("permissions", ("chmod", "chown", "setfacl", "grant ", "revoke ", "sudo")),
    ("payments", ("payment", "transfer", "charge", "invoice")),
    ("migrations", ("drop table", "truncate", "alter table", "migrate")),
    ("auth", ("password", "credential", "login", "token")),
)


class GateClassification(BaseModel):
    """Stricter of the intake and observed-diff gate sets.

    ``overflow`` says an input exceeded :data:`MAX_PATHS`; ``hold`` means a
    human is required regardless of the named gates (overflow, missing diff,
    conflicting classification or a sensitive declared operation).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    gates: tuple[str, ...] = ()
    intended_gates: tuple[str, ...] = ()
    observed_gates: tuple[str, ...] = ()
    overflow: bool = False
    hold: bool = False
    reasons: tuple[str, ...] = ()


def _normalized_path(raw: object) -> str:
    """Win32-safe, case-folded path (trailing dots/spaces stripped), as segments."""
    return "/".join(_normalize_segments(raw))


def _gate_names(paths: Sequence[str]) -> set[str]:
    """Every gate over the COMPLETE list, in bounded batches (never truncated)."""
    gates: set[str] = set()
    for start in range(0, len(paths), MAX_BATCH):
        for raw in paths[start : start + MAX_BATCH]:
            path = _normalized_path(raw)
            for gate, markers in _GATE_MARKERS.items():
                if any(marker in path for marker in markers):
                    gates.add(gate)
            # Migrations are high risk even though the marker table has no
            # entry for them (the high independence rule, not the medium table).
            if "migration" in path:
                gates.add("migrations")
    return gates


def required_human_gates(paths: Iterable[str]) -> tuple[str, ...]:
    """Return the sorted gate names touched by *paths*, fail-closed on bad input.

    The complete list is scanned in bounded batches - an entry beyond
    :data:`MAX_PATHS` is never silently dropped. Callers that need the overflow
    signal use :func:`classify_risk`.
    """
    return tuple(sorted(_gate_names([str(raw) for raw in paths])))


def classify_risk(
    intended_paths: Iterable[str] = (),
    observed_paths: Iterable[str] = (),
    *,
    observed_diff_available: bool = True,
    declared_operations: Mapping[str, str] | None = None,
    conflicting: bool = False,
) -> GateClassification:
    """Classify risk twice and keep the stricter result.

    Intake (the intended scope) and the complete observed diff are classified
    separately and unioned: the stricter set always wins. A missing observed
    diff, a conflicting classification or a sensitive declared operation sets
    ``hold`` - none of them can lower the risk. An input longer than
    :data:`MAX_PATHS` sets ``overflow`` (and ``hold``) but is still fully
    scanned, so a sensitive path at any position is detected.
    """
    intended = [str(raw) for raw in intended_paths]
    observed = [str(raw) for raw in observed_paths]
    intended_gates = _gate_names(intended)
    observed_gates = _gate_names(observed)
    gates = intended_gates | observed_gates
    reasons: list[str] = []
    hold = False
    overflow = len(intended) > MAX_PATHS or len(observed) > MAX_PATHS
    if overflow:
        reasons.append(f"path_overflow:{max(len(intended), len(observed))}>{MAX_PATHS}")
        hold = True
    if not observed_diff_available:
        reasons.append("missing_observed_diff")
        hold = True
    if conflicting:
        reasons.append("conflicting_classification")
        hold = True
    for path, operation in (declared_operations or {}).items():
        text = str(operation).lower()
        hit = False
        for gate, markers in _OPERATION_MARKERS:
            if any(marker in text for marker in markers):
                gates.add(gate)
                hit = True
        if hit:
            reasons.append(f"sensitive_operation:{str(path)[:80]}")
            hold = True
    return GateClassification(
        gates=tuple(sorted(gates)),
        intended_gates=tuple(sorted(intended_gates)),
        observed_gates=tuple(sorted(observed_gates)),
        overflow=overflow,
        hold=hold,
        reasons=tuple(reasons),
    )
