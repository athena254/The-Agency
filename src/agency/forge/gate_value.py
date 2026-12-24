"""Shared gate coercion for the Forge release surfaces.

One definition instead of a copy in merge_queue, ship, github_release and
remote_merge. A mapping's ``gate``/``status`` key wins over an attribute; for
plain dicts and plain objects the two can never both apply.
"""

from __future__ import annotations

from typing import Any


def gate_value(obj: Any) -> str:
    """Coerce a gate-ish value to its upper-case PASS/FAIL/text form."""
    if obj is None:
        return "FAIL"
    if isinstance(obj, bool):
        return "PASS" if obj else "FAIL"
    if isinstance(obj, str):
        return obj.upper()
    if isinstance(obj, dict):
        for key in ("gate", "status"):
            if key in obj:
                return str(obj[key]).upper()
    gate = getattr(obj, "gate", None)
    if gate is not None:
        return str(gate).upper()
    return str(obj).upper()
