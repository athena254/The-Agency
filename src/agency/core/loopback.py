"""Shared loopback-only bind validation for every Agency server entry point."""

from __future__ import annotations

import ipaddress

LOOPBACK_BIND_ERROR = "bind host must be loopback (127.0.0.1, ::1 or localhost)"


def is_loopback_bind_host(host: str | None) -> bool:
    """Return True only for loopback literals; never resolve DNS here."""
    if not isinstance(host, str):
        return False
    candidate = host.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if candidate.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def require_loopback_bind_host(host: str | None) -> str:
    """Return a loopback bind host; refuse wildcard, public and empty hosts."""
    candidate = host.strip() if isinstance(host, str) else ""
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if candidate.casefold() == "localhost":
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        raise ValueError(LOOPBACK_BIND_ERROR) from None
    if not address.is_loopback:
        raise ValueError(LOOPBACK_BIND_ERROR)
    return str(address)


__all__ = ["LOOPBACK_BIND_ERROR", "is_loopback_bind_host", "require_loopback_bind_host"]
