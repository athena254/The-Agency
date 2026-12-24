"""The channel acceptance runbook must cover every channel adapter on disk.

An adapter is a provider module in ``src/agency/gateway/`` - any module there
that is not shared infrastructure. When a new adapter appears (or one is
removed) without the matching runbook row, this test fails: no channel can be
qualified by another channel's proof.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GATEWAY = REPO / "src" / "agency" / "gateway"
RUNBOOK = REPO / "docs" / "plans" / "channel-acceptance-runbook.md"

# Shared gateway plumbing, not a provider adapter. Adding another helper here
# means classifying it: infrastructure extends this set, an adapter gets a
# runbook row instead.
INFRASTRUCTURE = frozenset(
    {
        "__init__",
        "bridge",
        "channel_controls",
        "channel_ingress",
        "channel_jobs",
        "channel_keys",
        "contract",
        "lease_recovery",
        "profiles",
        "provider_http",
        "webhook",
    }
)

# One registry row: | <adapter> | `src/agency/gateway/<module>.py` | ...
_ROW = re.compile(
    r"^\|\s*([a-z0-9][a-z0-9_-]*)\s*\|\s*`?(src/agency/gateway/[a-z0-9_]+\.py)`?\s*\|"
)


def adapter_modules() -> set[str]:
    """Provider adapter module stems present on disk, by the packaging rule."""
    return {path.stem for path in GATEWAY.glob("*.py")} - INFRASTRUCTURE


def registry_rows() -> dict[str, str]:
    """Adapter name -> module path, read from the runbook's registry table."""
    assert RUNBOOK.is_file(), f"missing runbook: {RUNBOOK}"
    rows: dict[str, str] = {}
    for line in RUNBOOK.read_text(encoding="utf-8").splitlines():
        match = _ROW.match(line)
        if match is not None:
            rows[match.group(1)] = match.group(2)
    return rows


def test_runbook_lists_every_gateway_adapter() -> None:
    adapters = adapter_modules()
    # Discovery must actually find something; an empty set would pass silently.
    assert adapters, f"no channel adapters discovered under {GATEWAY}"
    missing = sorted(adapters - set(registry_rows()))
    assert not missing, (
        f"adapter(s) on disk without a runbook row: {missing}; "
        "add a row to docs/plans/channel-acceptance-runbook.md"
    )


def test_runbook_registry_has_no_stale_rows() -> None:
    adapters = adapter_modules()
    rows = registry_rows()
    stale = sorted(set(rows) - adapters)
    assert not stale, (
        f"runbook row(s) without an adapter on disk: {stale}; remove the row or restore the module"
    )
    wrong_path = {
        name: path
        for name, path in rows.items()
        if name in adapters and path != f"src/agency/gateway/{name}.py"
    }
    assert not wrong_path, f"runbook row(s) name the wrong module: {wrong_path}"
