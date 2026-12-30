"""One exact resource call within an already fenced, verified bridge execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import Lock
from typing import Any

from agency.consensus.grants import ExecutionGrant, GrantLedger
from agency.peers.canonical import digest_json

ResourceGuard = Callable[[str, Mapping[str, Any]], None]


def resource_digest(action: str, payload: Mapping[str, Any]) -> str:
    """Commit this digest in the proposal before voting."""
    return digest_json({"action": action, "payload": dict(payload)})


@dataclass(frozen=True)
class GuardedEffect:
    """The caller recovers approved_digest from independently verified decision evidence."""

    approved_digest: str
    committed_time_ms: Callable[[], int]
    execute: Callable[[ResourceGuard], str]

    def run(self, grant: ExecutionGrant, ledger: GrantLedger) -> str:
        # The bridge already verified and consumed the signed grant. Check mutable
        # conditions again after resource selection, immediately before the write.
        lock = Lock()
        active = True
        used = False

        def guard(action: str, payload: Mapping[str, Any]) -> None:
            nonlocal used
            if resource_digest(action, payload) != self.approved_digest:
                raise PermissionError("resource differs from approved proposal")
            with lock:
                if not active or used:
                    raise PermissionError("resource authorization unavailable")
                now = self.committed_time_ms()
                if type(now) is not int or not grant.issued_at_ms <= now < grant.expires_at_ms:
                    raise PermissionError("outside grant lifetime")
                if grant.digest in ledger.revoked_digests:
                    raise PermissionError("grant revoked")
                used = True

        try:
            outcome = self.execute(guard)
        finally:
            with lock:
                active = False
        if not used:
            raise PermissionError("resource never checked authorization")
        return outcome
