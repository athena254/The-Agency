# ADR-005: Lattice governance and governed memory

**Date**: 2026-11-27
**Status**: accepted (owner decisions recorded 2026-11-27)
**Deciders**: owner

## Context

`SPEC_PEER_LATTICE_GOVERNANCE.md` defines the target: agents are peers, every
affected consumer has a say, and no Butler/orchestrator/user string may decide
alone. Current `lattice/governance.py` is a process-local prototype with an
immediate `user` override. `memory/sms/scope.py` binds memory to one principal
but has no lattice decision or field policy.

## Decision

1. **General decisions**: the Lattice snapshots the affected set from recorded
   relationships, with a reason per member, and asks every member. Approval
   requires BOTH a simple majority of the affected set AND an explicit approve
   threshold (default `0.66`) recorded in the proposal's policy version. A
   `deny` is recorded evidence, not a veto. Missing input blocks until the
   deadline, then fails closed.
2. **Memory-access decisions**: same as above, PLUS any explicit `deny` from the
   owning principal or a recorded consumer vetoes disclosure. No `deny`, plus
   majority, plus threshold, are required to grant.
3. **Memory fields**: full per-field policy with levels `none | metadata |
   read | write`; default taxonomy fields `content`, `title`, `tags`, `tier`,
   `created_at`. A decision issues a time-limited, SQL-bound scoped view with
   no unscoped fallback.
4. **Ownership**: the owning principal plus recorded consumers are affected;
   caller-supplied agent ids are never accepted as owners.
5. **Substrate**: four peer processes on one machine, separate keys/stores,
   tmkms-held Ed25519 validator keys, strict genesis, CometBFT `0.38.26`,
   deterministic ABCI transitions. Independent-host resilience is out of scope
   (ADR-004); no host-independent claim.

## Alternatives Considered

- **Reputation-weighted majority**: rejected as the binding rule; reputation
  remains evidence only unless separately approved.
- **Single-user/orchestrator decision**: rejected by the spec; no central
  authority.
- **Host-independent peers**: rejected; the product is single-machine.

## Consequences

Positive: affected peers genuinely decide; locked memory has a recorded,
field-level grant path; single-host design is preserved.
Negative: an offline affected agent can stall a decision until deadline;
field-level policy adds design surface. Mitigation: deadline fail-closed,
minimal default taxonomy, and audit of every ballot and grant.
