"""Resource-side actuator fencing and idempotent finality receipts (A4/P2).

This is the actuator-side companion to :mod:`agency.consensus.grant_guard`: a
caller-supplied actuator is wrapped so that each grant is verified at the point
of use, each resource advances a monotonic fencing token, and each executed
grant digest replays its recorded outcome exactly once. Verification is fully
delegated to :func:`agency.consensus.grant_guard.enforce_grant` and the real
grant types; no parallel grant model is introduced.

Deterministic and local: no wall clock, no randomness, no network and no
external side effect beyond the single actuator call. Committed time is supplied
by the caller as ``bft_time_ms``. Receipts are append-only;
:class:`FencingStateStore` persists resource tokens, executed grant digests and
a chained receipt log to SQLite. External-resource reconciliation remains a
follow-up.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Final, Protocol, Self

from agency.consensus.grant_guard import enforce_grant
from agency.consensus.grants import ExecutionGrant, GrantLedger, GrantVerification
from agency.peers.canonical import (
    SchemaError,
    canonical_json,
    digest_hex,
    validate_digest,
    validate_string,
    validate_u64,
)

__all__ = [
    "EXECUTION_INTENT_STATES",
    "ExecutionIntent",
    "FencedActuator",
    "FencingAttempt",
    "FencingInput",
    "FencingRejection",
    "FencingStateStore",
    "FencingStoreError",
    "FinalityReceipt",
    "fencing_from_payload",
    "fencing_from_state_token",
]

_FINALITY_DOMAIN: Final = "actuator-finality-v1"
_TOKEN_DOMAIN: Final = "fencing-store-token-v1"
_LOG_DOMAIN: Final = "fencing-store-log-v1"
_INTENT_DOMAIN: Final = "fencing-intent-v1"
_INTENT_LOG_DOMAIN: Final = "fencing-intent-log-v1"
_GENESIS_CHAIN: Final = "0" * 64
EXECUTION_INTENT_STATES: Final = frozenset({"INTENT", "RECEIPTED", "UNCERTAIN"})
_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS resource_tokens (
    resource_id TEXT PRIMARY KEY,
    token INTEGER NOT NULL,
    integrity_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS executed_grants (
    grant_digest TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    fencing_token INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    integrity_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipt_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_digest TEXT NOT NULL,
    integrity_digest TEXT NOT NULL,
    chain_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_intents (
    grant_digest TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    token INTEGER NOT NULL,
    state TEXT NOT NULL,
    integrity_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intent_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_digest TEXT NOT NULL,
    integrity_digest TEXT NOT NULL,
    chain_digest TEXT NOT NULL
);
"""


class FencingRejection(str, Enum):
    """Closed set of deterministic fencing-layer failures."""

    STALE_TOKEN = "stale_token"
    CONFLICTING_OUTCOME = "conflicting_outcome"
    CONFLICTING_RESOURCE = "conflicting_resource"


@dataclass(frozen=True, slots=True)
class FencingInput:
    """Resource-scoped fencing values passed into one actuator call."""

    expected_current: int
    next_token: int

    def __post_init__(self) -> None:
        validate_u64(self.expected_current, "expected_current")
        validate_u64(self.next_token, "next_token")
        if self.next_token != self.expected_current + 1:
            raise SchemaError("next_token must be expected_current + 1")


def fencing_from_payload(payload: Mapping[str, Any]) -> FencingInput:
    """Read fencing values from a validated grant payload when one is available."""

    return FencingInput(
        expected_current=validate_u64(payload.get("expected_current"), "expected_current"),
        next_token=validate_u64(payload.get("next_token"), "next_token"),
    )


def fencing_from_state_token(state_token: int) -> FencingInput:
    """Derive fencing values from an explicit caller-supplied resource state token."""

    current = validate_u64(state_token, "state_token")
    return FencingInput(expected_current=current, next_token=current + 1)


@dataclass(frozen=True, slots=True)
class FinalityReceipt:
    """Append-only outcome record binding a grant digest to one fenced effect."""

    grant_digest: str
    resource_id: str
    fencing_token: int
    outcome: str

    def __post_init__(self) -> None:
        validate_string(self.grant_digest, "grant_digest", maximum=128)
        validate_string(self.resource_id, "resource_id", maximum=128)
        validate_u64(self.fencing_token, "fencing_token")
        validate_string(self.outcome, "outcome", maximum=4096)

    def body(self) -> dict[str, Any]:
        """Canonical projection; excludes no field, including the effect outcome."""

        return {
            "domain": _FINALITY_DOMAIN,
            "grant_digest": self.grant_digest,
            "resource_id": self.resource_id,
            "fencing_token": self.fencing_token,
            "outcome": self.outcome,
        }

    def canonical(self) -> bytes:
        return canonical_json(self.body())

    def digest(self) -> str:
        return digest_hex(self.canonical())


class FencingStoreError(ValueError):
    """A persisted fencing record failed closed validation, or the store is closed."""


@dataclass(frozen=True, slots=True)
class ExecutionIntent:
    """Durable pre-effect intent for one fenced execution (§18b).

    Written in the same transaction that reserves the fencing token, before
    the consequential effect runs. ``finalize`` transitions it to
    ``RECEIPTED`` atomically with the finality receipt; startup reconcile
    transitions a receipt-less ``INTENT`` to ``UNCERTAIN`` (never replayed).
    """

    grant_digest: str
    task_id: str
    resource_id: str
    token: int
    state: str

    def __post_init__(self) -> None:
        validate_digest(self.grant_digest, "grant_digest")
        validate_string(self.task_id, "task_id", maximum=128)
        validate_string(self.resource_id, "resource_id", maximum=128)
        validate_u64(self.token, "token")
        if self.state not in EXECUTION_INTENT_STATES:
            raise SchemaError("execution intent state is not INTENT, RECEIPTED or UNCERTAIN")

    def body(self) -> dict[str, Any]:
        return {
            "domain": _INTENT_DOMAIN,
            "grant_digest": self.grant_digest,
            "task_id": self.task_id,
            "resource_id": self.resource_id,
            "token": self.token,
            "state": self.state,
        }

    def integrity(self) -> str:
        return digest_hex(canonical_json(self.body()))

    def transitioned(self, state: str) -> ExecutionIntent:
        return ExecutionIntent(
            grant_digest=self.grant_digest,
            task_id=self.task_id,
            resource_id=self.resource_id,
            token=self.token,
            state=state,
        )


def _token_integrity(resource_id: str, token: int) -> str:
    return digest_hex(
        canonical_json(
            {
                "domain": _TOKEN_DOMAIN,
                "resource_id": resource_id,
                "token": token,
            }
        )
    )


def _chain_digest(previous: str, receipt_digest: str) -> str:
    return digest_hex(
        canonical_json(
            {
                "domain": _LOG_DOMAIN,
                "previous": previous,
                "receipt_digest": receipt_digest,
            }
        )
    )


def _intent_chain_digest(previous: str, integrity: str) -> str:
    return digest_hex(
        canonical_json(
            {
                "domain": _INTENT_LOG_DOMAIN,
                "previous": previous,
                "integrity_digest": integrity,
            }
        )
    )


class _FencingState(Protocol):
    @property
    def receipts(self) -> tuple[FinalityReceipt, ...]: ...

    def receipt(self, grant_digest: str) -> FinalityReceipt | None: ...

    def token(self, resource_id: str) -> int: ...

    def ensure_token(self, resource_id: str, expected_current: int) -> None: ...

    def commit(self, *, resource_id: str, next_token: int, receipt: FinalityReceipt) -> None: ...


class _InMemoryFencingState:
    def __init__(self) -> None:
        self._tokens: dict[str, int] = {}
        self._outcomes: dict[str, FinalityReceipt] = {}
        self._receipts: list[FinalityReceipt] = []

    @property
    def receipts(self) -> tuple[FinalityReceipt, ...]:
        return tuple(self._receipts)

    def receipt(self, grant_digest: str) -> FinalityReceipt | None:
        return self._outcomes.get(grant_digest)

    def token(self, resource_id: str) -> int:
        return self._tokens.get(resource_id, 0)

    def ensure_token(self, resource_id: str, expected_current: int) -> None:
        if resource_id not in self._tokens:
            self._tokens[resource_id] = expected_current

    def commit(self, *, resource_id: str, next_token: int, receipt: FinalityReceipt) -> None:
        self._tokens[resource_id] = next_token
        self._outcomes[receipt.grant_digest] = receipt
        self._receipts.append(receipt)


class FencingStateStore:
    """SQLite-backed fencing state used as a drop-in actuator state backend.

    Resource tokens, executed grant digests and a chained append-only receipt
    log are loaded on open and written through on each commit. Every persisted
    record carries a canonical integrity digest and the log is hash-chained, so
    a modified, missing or reordered record makes opening the store fail closed.

    §18b: execution intents (durable INTENT before the effect) live here too,
    each transition appended to a hash-chained ``intent_log``. The connection
    is verified ``synchronous=FULL`` at open (AssignmentJournal discipline) so
    a committed INTENT survives a crash.
    """

    def __init__(self, *, db_path: str | Path = ":memory:") -> None:
        self._tokens: dict[str, int] = {}
        self._outcomes: dict[str, FinalityReceipt] = {}
        self._receipts: list[FinalityReceipt] = []
        self._intents: dict[str, ExecutionIntent] = {}
        self._last_chain: str = _GENESIS_CHAIN
        self._last_intent_chain: str = _GENESIS_CHAIN
        self._conn: sqlite3.Connection | None = sqlite3.connect(str(db_path))
        try:
            # Shared-backend discipline (gaps.md #9/#19): WAL keeps readers
            # unblocked while the single writer connection commits; a no-op for
            # ``:memory:`` stores. synchronous=FULL is verified, never assumed.
            mode = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
            self._conn.execute("PRAGMA synchronous=FULL")
            synchronous = self._conn.execute("PRAGMA synchronous").fetchone()
            if synchronous is None or synchronous[0] != 2:
                raise FencingStoreError("SQLite did not enable synchronous=FULL")
            if str(db_path) != ":memory:" and (mode is None or mode[0] != "wal"):
                raise FencingStoreError("SQLite did not enable WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
            self._load()
        except (SchemaError, FencingStoreError) as exc:
            self.close()
            raise FencingStoreError(f"corrupt durable fencing store: {exc}") from exc
        except BaseException:
            self.close()
            raise

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise FencingStoreError("fencing store is closed")
        return self._conn

    def _load(self) -> None:
        conn = self._db()
        for resource_id, token, integrity in conn.execute(
            "SELECT resource_id, token, integrity_digest FROM resource_tokens"
        ):
            name = validate_string(resource_id, "resource_id", maximum=128)
            value = validate_u64(token, "token")
            validate_digest(integrity, "token integrity_digest")
            if integrity != _token_integrity(name, value):
                raise FencingStoreError("tampered resource token")
            self._tokens[name] = value
        for digest, resource_id, fencing_token, outcome, integrity in conn.execute(
            "SELECT grant_digest, resource_id, fencing_token, outcome, integrity_digest "
            "FROM executed_grants"
        ):
            grant_digest = validate_digest(digest, "grant_digest")
            receipt = FinalityReceipt(
                grant_digest=grant_digest,
                resource_id=resource_id,
                fencing_token=fencing_token,
                outcome=outcome,
            )
            validate_digest(integrity, "receipt integrity_digest")
            if receipt.digest() != integrity:
                raise FencingStoreError("tampered executed grant receipt")
            self._outcomes[grant_digest] = receipt
        previous = _GENESIS_CHAIN
        logged: list[str] = []
        query = (
            "SELECT seq, grant_digest, integrity_digest, chain_digest FROM receipt_log ORDER BY seq"
        )
        for seq, digest, integrity, chain in conn.execute(query):
            validate_u64(seq, "receipt_log seq")
            grant_digest = validate_digest(digest, "logged grant_digest")
            validate_digest(integrity, "logged integrity_digest")
            validate_digest(chain, "chain_digest")
            logged_receipt = self._outcomes.get(grant_digest)
            if logged_receipt is None or logged_receipt.digest() != integrity:
                raise FencingStoreError("receipt log entry does not match a stored receipt")
            if _chain_digest(previous, integrity) != chain:
                raise FencingStoreError("tampered receipt log chain")
            logged.append(grant_digest)
            self._receipts.append(logged_receipt)
            previous = chain
        if len(logged) != len(self._outcomes) or set(logged) != set(self._outcomes):
            raise FencingStoreError("receipt log is incomplete")
        self._last_chain = previous
        intents_query = (
            "SELECT grant_digest, task_id, resource_id, token, state, integrity_digest "
            "FROM execution_intents ORDER BY rowid"
        )
        for digest, task_id, resource_id, token, state, integrity in conn.execute(intents_query):
            intent = ExecutionIntent(
                grant_digest=validate_digest(digest, "intent grant_digest"),
                task_id=task_id,
                resource_id=resource_id,
                token=token,
                state=state,
            )
            validate_digest(integrity, "intent integrity_digest")
            if intent.integrity() != integrity:
                raise FencingStoreError("tampered execution intent")
            self._intents[intent.grant_digest] = intent
        intent_previous = _GENESIS_CHAIN
        last_event: dict[str, str] = {}
        intent_log_query = (
            "SELECT seq, grant_digest, integrity_digest, chain_digest FROM intent_log ORDER BY seq"
        )
        for seq, digest, integrity, chain in conn.execute(intent_log_query):
            validate_u64(seq, "intent_log seq")
            intent_digest = validate_digest(digest, "logged intent grant_digest")
            validate_digest(integrity, "logged intent integrity_digest")
            validate_digest(chain, "intent chain_digest")
            if intent_digest not in self._intents:
                raise FencingStoreError("intent log entry references an unknown intent")
            if _intent_chain_digest(intent_previous, integrity) != chain:
                raise FencingStoreError("tampered intent log chain")
            last_event[intent_digest] = integrity
            intent_previous = chain
        for intent_digest, intent in self._intents.items():
            if last_event.get(intent_digest) != intent.integrity():
                raise FencingStoreError("intent log does not end at the stored intent state")
            has_receipt = intent_digest in self._outcomes
            if intent.state == "RECEIPTED" and not has_receipt:
                raise FencingStoreError("receipted intent without a stored receipt")
            if intent.state != "RECEIPTED" and has_receipt:
                raise FencingStoreError("stored receipt without a receipted intent")
        self._last_intent_chain = intent_previous

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        self.close()

    @property
    def receipts(self) -> tuple[FinalityReceipt, ...]:
        return tuple(self._receipts)

    def receipt(self, grant_digest: str) -> FinalityReceipt | None:
        return self._outcomes.get(grant_digest)

    def token(self, resource_id: str) -> int:
        return self._tokens.get(resource_id, 0)

    def ensure_token(self, resource_id: str, expected_current: int) -> None:
        conn = self._db()
        if resource_id in self._tokens:
            return
        name = validate_string(resource_id, "resource_id", maximum=128)
        token = validate_u64(expected_current, "expected_current")
        conn.execute(
            "INSERT INTO resource_tokens (resource_id, token, integrity_digest) VALUES (?, ?, ?)",
            (name, token, _token_integrity(name, token)),
        )
        conn.commit()
        self._tokens[name] = token

    # ------------------------------------------------------------------ #
    # §18b execution intents
    # ------------------------------------------------------------------ #

    @property
    def intents(self) -> tuple[ExecutionIntent, ...]:
        return tuple(self._intents.values())

    def intent(self, grant_digest: str) -> ExecutionIntent | None:
        return self._intents.get(grant_digest)

    def uncertain_intents(self) -> tuple[ExecutionIntent, ...]:
        return tuple(i for i in self._intents.values() if i.state == "UNCERTAIN")

    def begin_intent(
        self,
        *,
        grant_digest: str,
        task_id: str,
        resource_id: str,
        token: int,
        expected_current: int,
    ) -> ExecutionIntent:
        """Reserve the token and durably record the INTENT in one transaction."""
        current = validate_u64(expected_current, "expected_current")
        reserved = validate_u64(token, "token")
        if reserved != current + 1:
            raise FencingStoreError("intent token must be expected_current + 1")
        intent = ExecutionIntent(
            grant_digest=validate_digest(grant_digest, "grant_digest"),
            task_id=validate_string(task_id, "task_id", maximum=128),
            resource_id=validate_string(resource_id, "resource_id", maximum=128),
            token=reserved,
            state="INTENT",
        )
        chain = _intent_chain_digest(self._last_intent_chain, intent.integrity())
        conn = self._db()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO resource_tokens (resource_id, token, integrity_digest) "
                    "VALUES (?, ?, ?) ON CONFLICT(resource_id) DO NOTHING",
                    (intent.resource_id, current, _token_integrity(intent.resource_id, current)),
                )
                conn.execute(
                    "INSERT INTO execution_intents "
                    "(grant_digest, task_id, resource_id, token, state, integrity_digest) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        intent.grant_digest,
                        intent.task_id,
                        intent.resource_id,
                        intent.token,
                        intent.state,
                        intent.integrity(),
                    ),
                )
                conn.execute(
                    "INSERT INTO intent_log (grant_digest, integrity_digest, chain_digest) "
                    "VALUES (?, ?, ?)",
                    (intent.grant_digest, intent.integrity(), chain),
                )
        except sqlite3.IntegrityError as exc:
            raise FencingStoreError("execution intent already exists for grant digest") from exc
        self._tokens.setdefault(intent.resource_id, current)
        self._intents[intent.grant_digest] = intent
        self._last_intent_chain = chain
        return intent

    def reconcile_uncertain(self) -> tuple[ExecutionIntent, ...]:
        """Mark every receipt-less INTENT as UNCERTAIN (hash-chained).

        Idempotent: RECEIPTED and already-UNCERTAIN intents are untouched, so
        startup can call this freely. Never replays an effect.
        """
        marked: list[ExecutionIntent] = []
        conn = self._db()
        for intent in list(self._intents.values()):
            if intent.state != "INTENT" or intent.grant_digest in self._outcomes:
                continue
            uncertain = intent.transitioned("UNCERTAIN")
            chain = _intent_chain_digest(self._last_intent_chain, uncertain.integrity())
            with conn:
                cursor = conn.execute(
                    "UPDATE execution_intents SET state = ?, integrity_digest = ? "
                    "WHERE grant_digest = ? AND state = 'INTENT'",
                    (uncertain.state, uncertain.integrity(), uncertain.grant_digest),
                )
                if cursor.rowcount != 1:
                    raise FencingStoreError("execution intent changed during reconcile")
                conn.execute(
                    "INSERT INTO intent_log (grant_digest, integrity_digest, chain_digest) "
                    "VALUES (?, ?, ?)",
                    (uncertain.grant_digest, uncertain.integrity(), chain),
                )
            self._intents[uncertain.grant_digest] = uncertain
            self._last_intent_chain = chain
            marked.append(uncertain)
        return tuple(marked)

    def commit(self, *, resource_id: str, next_token: int, receipt: FinalityReceipt) -> None:
        if receipt.resource_id != resource_id:
            raise FencingStoreError("receipt resource does not match the fenced resource")
        token = validate_u64(next_token, "next_token")
        receipt_digest = receipt.digest()
        chain = _chain_digest(self._last_chain, receipt_digest)
        # §18b: when an INTENT was recorded at begin, RECEIPTED transitions in
        # the same transaction as the receipt (atomically — both or neither).
        intent = self._intents.get(receipt.grant_digest)
        receipted: ExecutionIntent | None = None
        intent_chain = self._last_intent_chain
        if intent is not None:
            if intent.resource_id != resource_id or intent.token != receipt.fencing_token:
                raise FencingStoreError("receipt does not match the recorded execution intent")
            if intent.state == "UNCERTAIN":
                raise FencingStoreError(
                    "fencing_uncertain: execution intent has no receipt and is never replayed"
                )
            if intent.state == "RECEIPTED":
                raise FencingStoreError("grant digest was already executed")
            receipted = intent.transitioned("RECEIPTED")
            intent_chain = _intent_chain_digest(self._last_intent_chain, receipted.integrity())
        conn = self._db()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO resource_tokens (resource_id, token, integrity_digest) "
                    "VALUES (?, ?, ?) ON CONFLICT(resource_id) DO UPDATE SET "
                    "token = excluded.token, integrity_digest = excluded.integrity_digest",
                    (resource_id, token, _token_integrity(resource_id, token)),
                )
                conn.execute(
                    "INSERT INTO executed_grants "
                    "(grant_digest, resource_id, fencing_token, outcome, integrity_digest) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        receipt.grant_digest,
                        receipt.resource_id,
                        receipt.fencing_token,
                        receipt.outcome,
                        receipt_digest,
                    ),
                )
                conn.execute(
                    "INSERT INTO receipt_log (grant_digest, integrity_digest, chain_digest) "
                    "VALUES (?, ?, ?)",
                    (receipt.grant_digest, receipt_digest, chain),
                )
                if receipted is not None:
                    cursor = conn.execute(
                        "UPDATE execution_intents SET state = ?, integrity_digest = ? "
                        "WHERE grant_digest = ? AND state = 'INTENT'",
                        (receipted.state, receipted.integrity(), receipted.grant_digest),
                    )
                    if cursor.rowcount != 1:
                        raise FencingStoreError("execution intent changed during commit")
                    conn.execute(
                        "INSERT INTO intent_log (grant_digest, integrity_digest, chain_digest) "
                        "VALUES (?, ?, ?)",
                        (receipted.grant_digest, receipted.integrity(), intent_chain),
                    )
        except sqlite3.IntegrityError as exc:
            raise FencingStoreError("grant digest was already executed") from exc
        self._tokens[resource_id] = token
        self._outcomes[receipt.grant_digest] = receipt
        self._receipts.append(receipt)
        self._last_chain = chain
        if receipted is not None:
            self._intents[receipted.grant_digest] = receipted
            self._last_intent_chain = intent_chain


@dataclass(frozen=True, slots=True)
class FencingAttempt:
    """What the wrapper did with one grant, including verification and rejection."""

    executed: bool
    verification: GrantVerification | None
    receipt: FinalityReceipt | None
    rejection: FencingRejection | None

    @property
    def accepted(self) -> bool:
        return self.rejection is None and (self.verification is None or self.verification.ok)

    @property
    def outcome(self) -> str | None:
        return self.receipt.outcome if self.receipt is not None else None


class FencedActuator:
    """Verify, fence and execute a grant at most once per digest."""

    def __init__(
        self,
        ledger: GrantLedger,
        *,
        actuator: Callable[[ExecutionGrant], str],
        store: FencingStateStore | None = None,
    ) -> None:
        self._ledger = ledger
        self._actuator = actuator
        self._state: _FencingState = store if store is not None else _InMemoryFencingState()

    @property
    def receipts(self) -> tuple[FinalityReceipt, ...]:
        """Append-only receipt log in execution order."""

        return self._state.receipts

    def receipt(self, grant_digest: str) -> FinalityReceipt | None:
        return self._state.receipt(grant_digest)

    def token(self, resource_id: str) -> int:
        return self._state.token(resource_id)

    def execute(
        self,
        grant: ExecutionGrant,
        *,
        bft_time_ms: int,
        resource_id: str,
        fencing: FencingInput,
        expected_outcome: str | None = None,
    ) -> FencingAttempt:
        """Verify, replay or execute ``grant`` against one fenced resource."""

        validate_string(resource_id, "resource_id", maximum=128)
        digest = grant.digest
        existing = self._state.receipt(digest)
        if existing is not None:
            if expected_outcome is not None and expected_outcome != existing.outcome:
                return FencingAttempt(False, None, existing, FencingRejection.CONFLICTING_OUTCOME)
            if existing.resource_id != resource_id:
                return FencingAttempt(False, None, existing, FencingRejection.CONFLICTING_RESOURCE)
            return FencingAttempt(False, None, existing, None)

        verification = enforce_grant(grant, ledger=self._ledger, bft_time_ms=bft_time_ms)
        if not verification.ok:
            return FencingAttempt(False, verification, None, None)

        self._state.ensure_token(resource_id, fencing.expected_current)
        if self._state.token(resource_id) != fencing.expected_current:
            return FencingAttempt(False, verification, None, FencingRejection.STALE_TOKEN)

        outcome = self._actuator(grant)
        receipt = FinalityReceipt(digest, resource_id, fencing.next_token, outcome)
        self._state.commit(resource_id=resource_id, next_token=fencing.next_token, receipt=receipt)
        return FencingAttempt(True, verification, receipt, None)
