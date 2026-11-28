"""Thin decision-identity adapter for the ideal software factory.

The factory prepares decision packets; a named human owner decides. The
authoritative decision rules live in :mod:`agency.autonomy.decisions` and
the append-only audit trail in :mod:`agency.kernel.audit`. This module adds
no authority and persists nothing: it only derives a stable, bounded id so
a packet, its rubric and its subject share one key across those existing
seams. It is preserved as a forge-local adapter, not a second decision
engine or ledger; no agent can decide or record anything through it.

No external process, dynamic execution/import, network or filesystem write.
"""

from __future__ import annotations

from agency.forge.correlation import make_key

MAX_FIELD_CHARS = 200


def make_decision_id(task_id: str, rubric: str, subject: str) -> str:
    """Return a stable, bounded sha256 key for one decision packet.

    Blank or oversized fields are rejected: a decision id must not collapse
    distinct packets onto an empty or truncated key.
    """
    fields = (task_id, rubric, subject)
    for field in fields:
        if not isinstance(field, str) or not field.strip() or len(field) > MAX_FIELD_CHARS:
            raise ValueError("decision id fields must be nonblank strings within the bound")
    return make_key(*fields)


__all__ = ["MAX_FIELD_CHARS", "make_decision_id"]
