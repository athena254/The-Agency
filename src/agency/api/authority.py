"""Grant-verifying dependency for sensitive HTTP routers (Tier 6 / B0).

Replaces the former unconditional 503 with a fail-closed verifier. It is
deliberately NOT an owner-token switch (SPEC_KNOWN_PEER_PROTOCOL §5): every
request must carry a signed, task-scoped grant bound to the exact method+path,
verified against locally pinned membership, expiry, replay and revocation.

Intake routes (``POST /v1/tasks``, butler ``POST /v1/message``, gaps.md #18)
accept this grant as a first-class alternative to bearer tokens:
:func:`intake_dependency` routes any request presenting an ``Authorization``
header through the unchanged bearer path, and any request presenting only
``X-Agency-Grant`` through :func:`verify_grant_intake` — actuator-side
verification via :func:`agency.consensus.grant_guard.enforce_grant` (the nonce
is consumed at the point of use, so replays are rejected). Invalid, expired,
revoked or wrongly-scoped grants fail closed with 401/403 from a fixed public
catalog; bearer behaviour is byte-for-byte unchanged.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from typing import Any, Final, NoReturn

import structlog
from fastapi import FastAPI, HTTPException, Request, status

from agency.api.auth import Principal, require_principal
from agency.consensus.fencing import ExecutionIntent, FencingStateStore
from agency.consensus.fencing_commit import GrantFencingCommit
from agency.consensus.grant_guard import enforce_grant
from agency.consensus.grants import (
    GrantError,
    GrantRejection,
    grant_from_payload,
)
from agency.peers.genesis import GenesisError, load_genesis_from_env

log = structlog.get_logger(__name__)

GRANT_HEADER: Final = "X-Agency-Grant"

# Fixed public error catalog for intake grant failures (401 = the presented
# credential is invalid; 403 = valid-shaped credential, not usable here).
_INTAKE_401_REJECTIONS: Final[frozenset[GrantRejection]] = frozenset(
    {
        GrantRejection.MALFORMED,
        GrantRejection.INVALID_SIGNATURE,
        GrantRejection.UNAUTHORIZED_ISSUER,
        GrantRejection.INSUFFICIENT_SIGNERS,
        GrantRejection.MISSING_ATTESTATION,
        GrantRejection.MISSING_COVERAGE,
    }
)

READ_SCOPES: frozenset[str] = frozenset(
    {
        "GET /v1/agents",
        "GET /v1/tasks",
        "GET /v1/evidence",
        "GET /v1/governance/proposals",
        "GET /v1/risk",
        "GET /v1/bridges",
        "GET /v1/memory/search",
        "GET /v1/bridges/health",
    }
)


def _deny(detail: str = "Peer authorization is unavailable.") -> NoReturn:
    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def _is_read_scope(scope: str) -> bool:
    return any(scope == prefix or scope.startswith(prefix + "/") for prefix in READ_SCOPES)


def _writes_open() -> bool:
    return os.environ.get("AGENCY_V1_OPEN_WRITES", "").strip() == "1"


def _verify_finality(request: Request) -> None:
    """Policy placeholder: finality is UNDECIDED (spec §10), so writes stay
    closed unless an explicit owner policy and proof header are present."""
    if not os.environ.get("AGENCY_FINALITY_POLICY", "").strip():
        _deny("Finality policy is not configured; write routes remain closed.")
    raw = request.headers.get("X-Agency-Finality", "")
    if not raw:
        _deny("Finality proof is required for write routes.")
    try:
        proof: dict[str, Any] = json.loads(raw)
    except json.JSONDecodeError:
        _deny("Malformed finality proof.")
    if not isinstance(proof.get("app_hash"), str) or not proof["app_hash"].strip():
        _deny("Finality proof lacks an app hash.")
    if not isinstance(proof.get("height"), int) or proof["height"] < 1:
        _deny("Finality proof lacks a committed height.")


def require_peer_authority(request: Request) -> None:
    """Verify a signed grant for the exact HTTP scope, or fail closed."""
    ledger = getattr(request.app.state, "grant_ledger", None)
    membership = getattr(request.app.state, "peer_membership", None)
    if ledger is None or membership is None:
        _deny()

    scope = f"{request.method} {request.url.path}"
    is_read = _is_read_scope(scope)
    if not is_read and not _writes_open():
        _deny("Write routes are closed until owner policy enables them.")

    raw = request.headers.get("X-Agency-Grant", "")
    if not raw:
        _deny("Signed grant is required.")
    try:
        payload = json.loads(base64.b64decode(raw, validate=True).decode("utf-8"))
        grant = grant_from_payload(payload)
    except (ValueError, KeyError, TypeError, GrantError):
        _deny("Malformed signed grant.")

    if is_read and grant.task_id not in {scope, "READ"}:
        _deny("Grant is not scoped to this read route.")
    if not is_read and grant.task_id != scope:
        _deny("Grant is not scoped to this write route.")

    bft_time = getattr(request.app.state, "grant_bft_time_ms", None)
    if not isinstance(bft_time, int):
        _deny("No committed BFT time is available.")
    verification = ledger.verify(grant, bft_time_ms=bft_time)
    if not verification.ok:
        _deny(f"Grant rejected: {verification.reason.value if verification.reason else 'unknown'}")

    if scope.startswith("GET /v1/memory/search"):
        owner_scope = request.query_params.get("agent_id")
        if owner_scope and owner_scope not in grant.affected_consumers:
            _deny("Memory owner scope is not covered by the grant")

    if not is_read:
        _verify_finality(request)


# --------------------------------------------------------------------------- #
# Agent-intake verifier swap (gaps.md #21e)
# --------------------------------------------------------------------------- #

AGENT_INTAKE_ENABLE_ENV: Final = "AGENCY_AGENT_INTAKE_ENABLED"
AGENT_INTAKE_SHADOW_ENV: Final = "AGENCY_AGENT_INTAKE_SHADOW"
AGENT_INTAKE_SCOPE: Final = "POST /v1/agents"
AGENT_INTAKE_FINALITY_STATE: Final = "agent_intake_finality_verifier"

# The owner installs a real verifier on app.state; it returns True only after
# verifying the proof against committed chain state (signature, height, app
# hash). No implicit verifier is bundled, so an unset verifier stays 503.
AgentFinalityVerifier = Callable[[str], bool]


def _agent_intake_shadow_enabled() -> bool:
    """21e Stage-0 shadow: full verification, always deny (never register)."""
    return os.environ.get(AGENT_INTAKE_SHADOW_ENV, "").strip() == "1"


def require_agent_intake_authority(request: Request) -> None:
    """Verifier swap for agent creation: fail closed unless explicitly enabled.

    Replaces the generic peer-authority check on ``POST /v1/agents``. Authority
    requires the owner flag, a pinned genesis, an installed finality verifier
    and a grant scoped to this exact route. ``Authorization`` is never read and
    no principal is fabricated; the grant is enforced at the point of use so
    its nonce is consumed and a replay is refused.

    Stage-0 shadow (``AGENCY_AGENT_INTAKE_SHADOW=1``, gaps.md #21e): the full
    verification above runs unchanged — shadow stands in for the enable flag
    as the gate — but the dependency ALWAYS denies with 503 after logging the
    verified decision + grant digest. Nothing is ever registered in shadow.
    """
    shadow = _agent_intake_shadow_enabled()
    if not shadow and os.environ.get(AGENT_INTAKE_ENABLE_ENV, "").strip() != "1":
        _deny()

    ledger = getattr(request.app.state, "grant_ledger", None)
    membership = getattr(request.app.state, "peer_membership", None)
    bft_time = getattr(request.app.state, "grant_bft_time_ms", None)
    verifier: AgentFinalityVerifier | None = getattr(
        request.app.state, AGENT_INTAKE_FINALITY_STATE, None
    )
    if ledger is None or membership is None or not isinstance(bft_time, int) or verifier is None:
        _deny("Agent intake requires a pinned genesis and an installed finality verifier.")

    raw = request.headers.get(GRANT_HEADER, "")
    if not raw:
        _deny("Signed grant is required.")
    try:
        payload = json.loads(base64.b64decode(raw, validate=True).decode("utf-8"))
        grant = grant_from_payload(payload)
    except (ValueError, KeyError, TypeError, GrantError):
        _deny("Malformed signed grant.")
    if grant.task_id != AGENT_INTAKE_SCOPE:
        _deny("Grant is not scoped to agent intake.")

    verification = enforce_grant(grant, ledger=ledger, bft_time_ms=bft_time)
    if not verification.ok:
        _deny(f"Grant rejected: {verification.reason.value if verification.reason else 'unknown'}")

    proof = request.headers.get("X-Agency-Finality", "")
    if not proof or not verifier(proof):
        _deny("Finality verification failed; agent intake remains closed.")

    if shadow:
        # Stage-0: verification passed, registration is still refused. The
        # grant nonce was consumed above; a replay of this grant is refused
        # on the next presentation exactly as on the live path.
        log.info(
            "api.agent_intake_shadow",
            decision="verified",
            grant_digest=verification.grant_digest,
            scope=AGENT_INTAKE_SCOPE,
        )
        _deny("Agent intake shadow mode: grant verified but registration is disabled.")

    request.state.auth_kind = "grant"
    request.state.grant_id = verification.grant_digest


# --------------------------------------------------------------------------- #
# Intake grant path (gaps.md #18 route-enforcement tail)
# --------------------------------------------------------------------------- #


def _reject_intake_grant(reason: GrantRejection | None) -> NoReturn:
    """Map a verification failure to the fixed 401/403 catalog. Fail closed."""

    label = reason.value if reason is not None else "unknown"
    if reason in _INTAKE_401_REJECTIONS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Grant rejected: {label}.",
        )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Grant rejected: {label}.",
    )


def verify_grant_intake(request: Request, scope: str) -> tuple[str, str]:
    """Verify the ``X-Agency-Grant`` header for an intake route. Fail closed.

    The grant's ``task_id`` field must equal the exact HTTP scope string
    (e.g. ``"POST /v1/tasks"``), matching the pinned write-route convention of
    :func:`require_peer_authority`. Verification runs through
    :func:`agency.consensus.grant_guard.enforce_grant`, so a first successful
    intake consumes the grant nonce at the point of use — any later
    presentation of the same grant is rejected as a replay.

    Returns
    -------
    (grant_digest, issuer_peer_id)
        Bound server-side; the caller identity for the intake comes from the
        verified grant, never from request input.

    Raises
    ------
    HTTPException
        503 when no grant ledger / committed BFT time is available, 401 on a
        malformed or cryptographically invalid grant, 403 on expired,
        revoked, replayed, wrong-epoch or wrongly-scoped grants.
    """

    ledger = getattr(request.app.state, "grant_ledger", None)
    if ledger is None:
        _deny()
    bft_time = getattr(request.app.state, "grant_bft_time_ms", None)
    if not isinstance(bft_time, int):
        _deny("No committed BFT time is available.")

    raw = request.headers.get(GRANT_HEADER, "")
    if not raw:
        _deny("Signed grant is required.")
    try:
        payload = json.loads(base64.b64decode(raw, validate=True).decode("utf-8"))
        grant = grant_from_payload(payload)
    except (ValueError, KeyError, TypeError, GrantError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed signed grant.",
        ) from None

    if grant.task_id != scope:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Grant is not scoped to this route.",
        )

    verification = enforce_grant(grant, ledger=ledger, bft_time_ms=bft_time)
    if not verification.ok:
        _reject_intake_grant(verification.reason)
    return verification.grant_digest, grant.issuer_peer_id


def intake_dependency(http_scope: str, required_scope: str):  # type: ignore[no-untyped-def]
    """Bearer-or-grant authentication dependency for an intake route.

    A request presenting an ``Authorization`` header always takes the bearer
    path (:func:`agency.api.auth.require_principal`) — its responses are
    byte-for-byte unchanged, and a presented bearer credential is never
    bypassed by a grant header. A request presenting only ``X-Agency-Grant``
    takes the grant path (:func:`verify_grant_intake`) and is bound to the
    verified grant issuer. With neither credential the call falls through to
    the bearer path, preserving today's exact 401/503 behaviour.

    ``request.state.auth_kind`` records ``"bearer"`` or ``"grant"`` and
    ``request.state.grant_id`` the verified grant digest (``None`` for
    bearer) for the intake audit trail.
    """

    async def dependency(request: Request) -> Principal:
        if request.headers.get("authorization") is not None:
            principal = await require_principal(request, required_scope)
            request.state.auth_kind = "bearer"
            request.state.grant_id = None
            return principal
        raw = request.headers.get(GRANT_HEADER, "")
        if raw:
            grant_digest, issuer_peer_id = verify_grant_intake(request, http_scope)
            request.state.auth_kind = "grant"
            request.state.grant_id = grant_digest
            # Least privilege: the verified issuer gets exactly the intake
            # scope, never owner capabilities.
            return Principal(issuer_peer_id, "peer", frozenset({required_scope}))
        principal = await require_principal(request, required_scope)
        request.state.auth_kind = "bearer"
        request.state.grant_id = None
        return principal

    return dependency


GRANT_STORE_DB_ENV: Final = "AGENCY_GRANT_STORE_DB"
GRANT_BFT_TIME_ENV: Final = "AGENCY_GRANT_BFT_TIME_MS"
DEFAULT_GRANT_BFT_TIME_MS: Final = 1000


def attach_grant_authority(application: FastAPI) -> None:
    """Attach grant state only when a strict, pinned genesis validates.

    Shared by the api and butler lifespans (gaps.md #18). The genesis path must
    be named by ``AGENCY_GENESIS_PATH``; there is no implicit fallback. The
    document is checked by :func:`agency.peers.genesis.load_genesis_from_env`
    (four distinct Ed25519 validator keys, equal voting power, chain ID and a
    matching digest) before any membership, registry or ledger is installed.
    A missing, malformed or mismatched genesis leaves every attribute ``None``,
    so the gated routes keep returning 503. This pins who may sign; it asserts
    no quorum and no finality.
    """

    for name in ("peer_authority", "peer_membership", "grant_ledger", "grant_bft_time_ms"):
        setattr(application.state, name, None)
    try:
        genesis = load_genesis_from_env()
    except GenesisError as exc:
        log.warning("api.authority.genesis_failed", error_type=type(exc).__name__)
        return
    if genesis is None:
        return
    try:
        from agency.consensus.grant_store import DurableGrantStore
        from agency.consensus.grants import GrantLedger
        from agency.peers.authority import PeerAuthority, PeerRegistry

        membership = genesis.membership
        registry = PeerRegistry()
        for validator in genesis.validators:
            registry.register_public_key(validator.peer_id, validator.public.fingerprint)
        application.state.peer_authority = PeerAuthority(membership, registry)
        application.state.peer_membership = membership
        store_db = os.environ.get(GRANT_STORE_DB_ENV, "").strip()
        if store_db:
            application.state.grant_ledger = DurableGrantStore(
                membership=membership, db_path=store_db
            )
        else:
            application.state.grant_ledger = GrantLedger(membership=membership)
        application.state.grant_bft_time_ms = int(
            os.environ.get(GRANT_BFT_TIME_ENV, str(DEFAULT_GRANT_BFT_TIME_MS))
        )
        log.info(
            "api.authority.genesis_loaded",
            chain_id=genesis.chain_id,
            digest=genesis.digest,
        )
    except BaseException as exc:  # noqa: BLE001 - startup must not crash
        application.state.peer_authority = None
        application.state.peer_membership = None
        application.state.grant_ledger = None
        application.state.grant_bft_time_ms = None
        log.warning("api.authority.genesis_failed", error_type=type(exc).__name__)


def detach_grant_authority(application: FastAPI) -> None:
    """Release the grant state installed by :func:`attach_grant_authority`.

    Closes a durable grant store (releasing its SQLite connection); in-memory
    ledgers and the pinned membership need no teardown.
    """

    ledger = getattr(application.state, "grant_ledger", None)
    close = getattr(ledger, "close", None)
    if callable(close):
        close()
    for name in ("peer_authority", "peer_membership", "grant_ledger", "grant_bft_time_ms"):
        setattr(application.state, name, None)


# --------------------------------------------------------------------------- #
# Downstream fencing commit (gaps.md #18 fencing-token tail)
# --------------------------------------------------------------------------- #

FENCING_DB_ENV: Final = "AGENCY_FENCING_DB"


def attach_fencing_commit(application: FastAPI, orchestrator: Any) -> GrantFencingCommit | None:
    """Install the downstream grant-fencing commit on ``orchestrator`` (gaps.md #18).

    Built only when a pinned genesis grant ledger exists — the same posture
    that opens the intake grant path. The executor then commits a fencing
    token bound to (grant digest, task id) before the consequential pipeline
    of a grant-admitted task runs and records an idempotent finality receipt
    after it. ``AGENCY_FENCING_DB`` points the fencing store at a durable WAL
    file; without it the store is per-process in-memory, mirroring
    ``AGENCY_GRANT_STORE_DB``. Without a grant ledger no fencer is built and
    the intake grant path is 503 anyway, so no grant-admitted task can exist;
    an orchestrator without a fencer refuses grant-admitted tasks fail-closed.

    Returns the fencer (also stored on ``app.state.fencing_commit``), or
    ``None`` when there is nothing to fence with.
    """

    ledger = getattr(application.state, "grant_ledger", None)
    if ledger is None:
        return None
    db_path = os.environ.get(FENCING_DB_ENV, "").strip() or ":memory:"
    try:
        fencer = GrantFencingCommit(store=FencingStateStore(db_path=db_path), ledger=ledger)
        # §18b startup reconcile (store marking): receipt-less INTENTs from a
        # crashed predecessor become UNCERTAIN here, BEFORE any dispatcher
        # start; the async pass below surfaces the task outcomes.
        marked = fencer.reconcile_uncertain()
        if marked:
            log.warning(
                "api.fencing_uncertain_reconciled",
                count=len(marked),
                grant_digests=[intent.grant_digest for intent in marked],
            )
    except Exception as exc:  # noqa: BLE001 - startup must not crash
        log.warning("api.fencing_commit_failed", error_type=type(exc).__name__)
        return None
    application.state.fencing_commit = fencer
    attach = getattr(orchestrator, "attach_grant_fencing", None)
    if callable(attach):
        attach(fencer)
    return fencer


async def reconcile_fencing_intents(
    application: FastAPI, orchestrator: Any
) -> tuple[ExecutionIntent, ...]:
    """Surface §18b UNCERTAIN intents as honest task FAILED outcomes.

    Runs at startup after :func:`attach_fencing_commit` marked receipt-less
    INTENTs UNCERTAIN and BEFORE the dispatcher starts, so no worker can pick
    a crash-window task up first. The task outcome is FAILED with a
    ``fencing_uncertain`` detail (no new TaskStatus); the effect is never
    auto-replayed. Idempotent: terminal tasks are left untouched.
    """

    fencer = getattr(application.state, "fencing_commit", None)
    if fencer is None:
        return ()
    fencer.reconcile_uncertain()
    uncertain: tuple[ExecutionIntent, ...] = fencer.uncertain_intents()
    if not uncertain:
        return uncertain
    from agency.kernel.tasks import TaskStatus

    manager = getattr(orchestrator, "_task_manager", None)
    for intent in uncertain:
        log.warning(
            "api.fencing_uncertain",
            grant_digest=intent.grant_digest,
            task_id=intent.task_id,
            resource_id=intent.resource_id,
        )
        if manager is None:
            continue
        try:
            task = await manager.get_task(intent.task_id)
            if task is None or task.status in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.BLOCKED,
            ):
                continue
            await manager.update_status(
                intent.task_id,
                TaskStatus.FAILED,
                error=(
                    "fencing_uncertain: execution intent "
                    f"{intent.grant_digest} has no finality receipt; the effect "
                    "may have run and was not replayed"
                ),
            )
        except (KeyError, ValueError) as exc:
            log.warning(
                "api.fencing_uncertain_task_update_failed",
                task_id=intent.task_id,
                error_type=type(exc).__name__,
            )
    return uncertain
