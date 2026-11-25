"""Agency CLI package.

Exposes the Typer application defined in :mod:`agency.cli.main` so both
``python -m agency.cli.main`` and the ``agency`` console script work::

    agency --help
    agency status
    agency agent list
"""

from __future__ import annotations

from agency.acp.cli import register as _register_acp
from agency.cli.main import app, main

_register_acp(app)

__all__ = ["app", "main"]
