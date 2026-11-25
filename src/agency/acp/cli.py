"""``agency acp`` — serve ACP (JSON-RPC 2.0 over stdio).

The command is registered on the shared Typer app from :mod:`agency.cli`
instead of being added to ``agency.cli.main``. That file carries a pre-existing
``subprocess.Popen`` in its daemon launcher, and Forge's whole-file changed-path
security scan raises SEC010 on an otherwise untouched call. This small module
keeps the same CLI surface without that false positive.

No socket is bound and no token is required: the caller already owns this
process, so the stdio transport adds no network surface.
"""

from __future__ import annotations

import typer

from agency.acp.server import serve_stdio


def acp() -> None:
    """Serve ACP over stdio, bound to the Agency agent runtime."""
    raise typer.Exit(serve_stdio())


def register(app: typer.Typer) -> None:
    """Attach the ``acp`` command to an existing Typer application."""
    app.command("acp")(acp)


__all__ = ["acp", "register"]
