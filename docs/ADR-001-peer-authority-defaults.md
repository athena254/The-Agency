# ADR-001: Beta peer-authority defaults

- Status: proposed — awaiting owner approval (no code may act on these defaults until accepted)
- Date: 2026-11-27
- Scope: `The-Agency` peer authority, grant intake, finality and delegation

## Context

The repository deliberately refuses to decide its peer failure model, quorum,
validator set and transport. `docs/SPEC_KNOWN_PEER_PROTOCOL.md:392-403` and
`docs/SPEC_BOUNDED_AUTONOMY_V1.md:138-152` list these as owner decisions;
`docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md:35` forbids consequential peer acts
until real certificates and actuator checks exist. `POST /v1/agents` is pinned
503 by `gaps.md:340-348`.

What already exists and is reused (not rebuilt): Ed25519 peer identities
(`src/agency/peers/identities.py`), closed-schema signed envelopes
(`peer_envelope.py`, `peers/envelope.py`), a durable per-peer hash-chained log
(`peers/log.py`), in-memory 3-of-4 ballot derivation (`peers/authority.py:107`),
a real socket ABCI host (`consensus/abci/host.py`), a deterministic ABCI
application (`consensus/app.py`), grant/fencing stores, and a four-node loopback
CometBFT lab (`lab/comet_agency_net.py`). None of these is authoritative today:
`peers/transport.py` is loopback-only, `peers/gossip.py` is in-process, and
`api/authority.py:82-99` has an UNDECIDED finality placeholder.

## Decision (recommended defaults, subject to owner approval)

1. **Validator set**: 4 initially pinned Ed25519 peer identities; any change is a
   signed, recorded membership operation, never an implicit config edit.
2. **Fault model**: crash-fault only for beta. Byzantine tolerance is explicitly
   out of scope; the existing lab `NOT_PROVED` list stays intact.
3. **Quorum**: 3-of-4 ballots for decisive acts. No single process, bearer token
   or `user` string may substitute.
4. **Ordering**: CometBFT `0.38.26` (the version already pinned by the lab),
   ABCI++ application already in `consensus/app.py`. Finality comes from a real
   committed `app_hash` at a height, verified against the pinned validator set;
   no header is fabricated.
5. **Transport**: authenticated peer transport with mTLS using owner-provisioned
   certificates. Locally generated test CA material is for the lab only and
   never accepted as production identity.
6. **Grant boundary**: delegation may only use task-scoped verified grants
   (`api/authority.py:162-252`) or the local `delegate_task` seam
   (`orchestrator.py:592`). Caller identity derives from the verified grant;
   never from a fabricated principal.
7. **Fail closed**: on missing genesis, missing certs, missing quorum, partition,
   or unverifiable finality, all consequential routes stay 503/FAILED. No
   best-effort downgrade to local authority.
8. **Agent intake remains 503** until a separate owner decision closes
   `gaps.md:340-348`. This ADR does not authorize agent creation/revocation.

## Consequences

- The peer program can be built and tested against concrete values instead of
  placeholder policy; the owner can accept or change any number before code
  lands.
- Crash-fault-only is an honest beta limit, not a security claim; adversarial
  and partition proofs remain caveats until A4/A7 are run.
- Real multi-host deployment is blocked on owner-provided CometBFT binary and
  production certificates. Until then the honest deliverable is keys/genesis,
  wired local grant/finality seams, the loopback lab, and explicit caveats.
- Reusing the existing primitives keeps the change small; no new consensus
  implementation, no new capability framework, no new plugin system.

## Activation gates (all required)

1. Owner accepts this ADR.
2. Real peer certificates and a pinned genesis are provisioned by the owner.
3. A4/A7 adversarial and fault evidence is recorded with honest caveats.
4. `POST /v1/agents` enablement is a separate owner decision.

## Alternatives considered

- **In-process lab as "peer authority"**: rejected; the repo explicitly forbids
  calling it authority.
- **Python BFT implementation**: rejected; KISS/YAGNI — reuse CometBFT.
- **Bearer-token switch for agent intake**: rejected; `gaps.md:340-348` requires
  a verifier swap and an owner decision, not a flag.
