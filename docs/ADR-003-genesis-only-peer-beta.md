# ADR-003: Peer authority remains genesis-validation-only for beta

**Date**: 2026-11-27
**Status**: accepted (beta scope)
**Deciders**: owner (ADR-001 accepted; owner infra not yet provisioned)

## Context

ADR-001 fixes the peer policy (4 validators, `>2/3` weighted quorum, f=1
Byzantine bound, CometBFT `0.38.26` digest-pinned, native Ed25519/STS P2P).
A strict genesis loader now validates an owner-provided document and leaves
grant authority detached/503 when it is absent or invalid. No validator/node
keys, pinned binary, independent hosts or adversarial evidence exist yet.

## Decision

For beta we ship genesis validation and fail-closed authority only. We do not
claim finality, quorum, decentralised execution or peer-authorised agent
creation. `POST /v1/agents` stays 503; the finality placeholder, ABCI production
launcher, actuator fencing/reconciliation and verifier swap remain explicit
follow-ups gated on owner infrastructure and decisions D-02..D-05.

## Alternatives Considered

- **Use the loopback CometBFT lab as authority**: rejected by ADR-001; the lab is
  harness evidence, not a peer.
- **Fabricate keys/genesis locally**: rejected; would invent identity.

## Consequences

Positive: beta has a real, validated configuration contract and honest 503
behaviour; no fake authority.
Negative/risk: consequential peer actions are unavailable; A4/A7 and independent
host proofs are pending. Mitigation: keep every unmet gate visible in
`docs/BETA_GAPS.md` and require owner provisioning before any finality code is
trusted.
