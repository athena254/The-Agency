"""Thin CLI shim for the private pilot health snapshot.

The implementation lives in ``agency.ops.status`` (``src/agency/ops/status.py``)
so it stays unit-testable; this wrapper only makes the checkout runnable
without an installed package or a preset ``PYTHONPATH``.

Usage:
    python scripts/ops_status.py [--data-dir DIR] [--backup-dir DIR] [--json]
    python scripts/ops_status.py --alert-webhook https://alerts.example/hook

Exit codes: 0 healthy, 1 warning, 2 critical.
"""

from __future__ import annotations


def _main() -> int:
    import sys
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from agency.ops.status import main

    return main()


if __name__ == "__main__":
    raise SystemExit(_main())
