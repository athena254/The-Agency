# ADR-001: Beta peer-authority defaults

- Status: accepted by owner 2026-11-27 (revisions to the original proposal)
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

## Decision (owner-accepted defaults)

1. **Validator set**: 4 equal-power Ed25519 **validator consensus keys** pinned in
   genesis. P2P node keys and human-attestation keys are separate roles with
   separate provisioning. Membership add/remove/rotation (D-02) is not decided
   here: it requires an owner decision, never an implicit config edit.
2. **Fault model**: `f=1` Byzantine safety bound (n=4, <1/3 faulty voting power),
   matching the threat class already selected in `SPEC_KNOWN_PEER_PROTOCOL.md:394`.
   Beta *evidence* covers crash and partition cases only; Byzantine adversarial
   proofs stay an explicit caveat until A4/A7 run. "Crash-fault only" is not a
   fault-model decision.
3. **Quorum**: `>2/3` of total voting power for consensus (3-of-4 at equal power),
   never a bare ballot count. No single process, bearer token or `user` string
   may substitute. Application approval thresholds and override conditions stay
   an owner decision (`SPEC_KNOWN_PEER_PROTOCOL.md:396`).
4. **Ordering**: CometBFT `0.38.26`, digest-pinned (current 0.38.x maintenance
   line; 0.40.x is a separate reviewed upgrade, not a beta change). The ABCI++
   application in `consensus/app.py` is reused. Finality comes from a real
   committed `app_hash` at a height, with commit signatures verified against the
   pinned validator set; `app_hash` must come from the ABCI app's own committed
   state, never a trusted header alone. Head anchoring remains an open decision
   (`SPEC_KNOWN_PEER_PROTOCOL.md:402`).
5. **Transport**: CometBFT's native Ed25519/STS authenticated secret connections
   with pinned `persistent_peers` and genesis chain ID. No duplicate PKI layer:
   mTLS-vs-Noise and certificate provisioning are explicitly deferred owner
   decisions (`SPEC_KNOWN_PEER_PROTOCOL.md:401`). Locally generated test material
   is lab-only.
6. **Grant boundary**: delegation may only use task-scoped verified grants
   (`api/authority.py:162-252`) or the local `delegate_task`/A2A seam. Caller
   identity derives from the verified grant; never from a fabricated principal.
7. **Fail closed**: on missing genesis/keys, quorum loss, partition, or
   unverifiable finality, all consequential routes stay 503/FAILED. No
   best-effort downgrade to local authority.
8. **Agent intake remains 503** until a separate owner decision closes
   `gaps.md:340-348`. This ADR does not authorize agent creation/revocation.

## Consequences

- The peer program can be built and tested against concrete values instead of
  accepted policy; changes require a new ADR, never an implicit config edit.
- Crash/partition-only *evidence* is an honest beta limit, not a security claim;
  the declared model remains f=1 Byzantine and adversarial proofs stay caveats
  until A4/A7 are run.
- Real multi-host deployment is blocked on owner-provisioned validator/node keys,
  a pinned genesis and a digest-pinned CometBFT binary. Until then the honest
  deliverable is local grant/finality seams, the loopback lab and explicit
  caveats; no mTLS/PKI layer is added.
- Reusing the existing primitives keeps the change small; no new consensus
  implementation, no new capability framework, no new plugin system.

## Activation gates (all required)

1. Owner accepts this ADR (done 2026-11-27).
2. Owner provisions validator/node keys and a pinned genesis; the CometBFT
   `0.38.26` binary is pinned by digest.
3. A4/A7 single-host and independent-host evidence is recorded with honest
   caveats (Byzantine proofs remain pending until run).
4. `POST /v1/agents` enablement: owner approved 2026-11-27 with gates intact;
   activation still requires the operator to set the flag, pinned genesis and
   finality proof. See `AGENT_INTAKE_ENABLEMENT.md`.

## Alternatives considered

- **In-process lab as "peer authority"**: rejected; the repo explicitly forbids
  calling it authority.
- **Python BFT implementation**: rejected; KISS/YAGNI — reuse CometBFT.
- **Bearer-token switch for agent intake**: rejected; `gaps.md:340-348` requires
  a verifier swap and an owner decision, not a flag.
