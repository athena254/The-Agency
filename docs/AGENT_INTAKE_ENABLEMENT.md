# Agent intake enablement (verifier swap) — owner decision and steps

Scope: single-host staging only. Owner decision recorded 2026-11-27: agent
intake MAY be enabled with all gates intact. This document records how; it does
**not** enable it in this repository: no flag is set, no proof is installed, and
no deployment, merge or release is performed. The decision is conditional —
the flag, pinned genesis, proof and signed grant must still be supplied by the
operator.

## What changed

`POST /v1/agents` no longer shares the generic peer-authority write gate. It
uses `agency.api.authority.require_agent_intake_authority`, an owner-gated
verifier (gaps.md #21e). All other agent routes keep the unchanged peer
authority gate. The route stays 503 by default.

Enabling requires all of the following at once. There is no bearer-token
switch and no fabricated principal: an `Authorization` header is never read by
the swapped verifier, and the request handler does not receive a synthesized
`Principal`. Authority comes only from a verified, task-scoped grant.

## Exact owner decision

The owner must explicitly decide to allow HTTP agent creation. This is the
separate decision named in `ADR-001-peer-authority-defaults.md` activation gate
4 and the release gate in `SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md` §35. Record
that decision before taking any step below. "I have a bearer token" or "writes
are open for tasks" is not that decision.

The decision is actionable only after the owner has:

1. provisioned a valid pinned genesis (four distinct Ed25519 validator keys,
   equal voting power, a chain ID and policy version, and a digest matching the
   canonical document) and pointed `AGENCY_GENESIS_PATH` at it. A missing,
   malformed or mismatched document leaves the route at 503; there is no
   implicit or locally generated genesis.
2. installed the finality verifier on `app.state.agent_intake_finality_verifier`.
   The repository now provides a verifier based on a 3-of-4 Ed25519 quorum
   attestation over `(chain_id, policy_version, height, app_hash)` from the
   pinned Agency validators (`src/agency/consensus/finality_proof.py`). It is
   installed at startup ONLY when `AGENCY_AGENT_INTAKE_ENABLED=1`,
   `AGENCY_GENESIS_PATH` points to a valid pinned genesis, and
   `AGENCY_FINALITY_PROOF_PATH` points to a valid signed proof. A missing or
   invalid proof leaves the route at 503. This is an application-level staging
   attestation, NOT CometBFT light-client finality or host-independent authority.
   Generate a proof with:
   `python scripts/make_finality_proof.py --genesis <genesis.json> --keys-json <fingerprint-to-PEM.json> --height H --app-hash <sha256> --out <proof.json>`.
   The existing presence-only `AGENCY_FINALITY_POLICY` placeholder is not used.
3. set the explicit flag `AGENCY_AGENT_INTAKE_ENABLED=1`. Any other value
   (including unset) keeps the route at 503.
4. set `AGENCY_V1_OPEN_WRITES=1` so the existing `create_app` default-deny
   middleware forwards `/v1/` writes to the router. Without it the middleware
   returns 503 before the verifier runs. This is a routing precondition, not an
   authentication bypass and not a bearer switch.
5. issued a signed execution grant whose `task_id` is exactly
   `"POST /v1/agents"`, valid against the pinned genesis membership, with a
   nonce, expiry and affected-set attestation. Bearer tokens cannot substitute
   for the grant.

Restart the server after changing env flags; the verifier is installed in
application startup code owned by the operator.

## Request shape once enabled

    POST /v1/agents
    X-Agency-Grant: <base64url-encoded JSON execution grant>
    X-Agency-Finality: <proof string passed verbatim to the installed verifier>
    Content-Type: application/json

    {"name": "intake-agent", "domain": "general"}

A successful call returns `201 Created` and registers one identity.
Registration itself grants no permissions. The verified grant's issuer is
recorded on `request.state.grant_id`; the grant nonce is consumed at the point
of use, so presenting the same grant again is refused as a replay.

## Fail-closed table

| Condition | Result |
| --- | --- |
| Owner flag unset or not `1` | 503, default detail, before any header is read |
| No valid pinned genesis (ledger/membership missing) | 503, "pinned genesis" |
| No finality verifier installed | 503, "pinned genesis and an installed finality verifier" |
| No `X-Agency-Grant` | 503, "Signed grant is required" |
| Malformed / cryptographically invalid grant | 503, "Malformed signed grant" |
| Grant scoped to any other route | 503, "not scoped to agent intake" |
| Grant rejected by the actuator guard (expired, revoked, replay, epoch, ...) | 503, "Grant rejected" |
| Missing proof or verifier returns `False` | 503, "Finality verification failed" |
| Bearer token only, no grant | 503, "Signed grant is required" |

To disable: unset `AGENCY_AGENT_INTAKE_ENABLED` (or remove the verifier, or remove
the genesis). The route returns to the default 503 immediately for new requests.

## Explicit non-goals

- No bearer-token switch: `Authorization` is not consulted by this verifier.
- No fabricated principal: no `Principal` is constructed from a grant or a
  caller string; the code path is dependency-only and the handler uses the
  registry directly.
- All writes remain grant-scoped and fail closed; other agent writes (DELETE,
  PATCH) still use the unchanged peer-authority gate.
- No auto-merge, commit, push, release or deployment is part of this change.
- No finality protocol, quorum, host-independent authority or production PKI is
  claimed. The verifier is an owner-supplied seam; correctness of that verifier
  is the owner's responsibility.

## Evidence (this worktree)

- `tests/test_agent_intake_enablement.py`: default 503, missing genesis,
  invalid finality, gated happy path with a stubbed verifier, bearer-not-a-switch,
  wrong-scope grant, replay refusal.
- `tests/test_agent_intake_boundary.py` and `tests/test_beta_http_cutover.py`:
  unchanged default-deny posture, including owner bearer tokens.
- `tests/test_http_grant_gate.py`: generic grant write gate unchanged.

## Remaining risk

The finality verifier is deliberately not implemented here; enabling depends
on an owner-provided, correctly implemented verifier and real committed chain
state. The flag and verifier are process-local configuration: an operator must
control who can set them. The env flag does not by itself prove a peer decision;
the owner decision above is a governance step outside this repository.
