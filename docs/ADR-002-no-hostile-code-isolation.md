# ADR-002: No hostile-code isolation claim on this host

**Date**: 2026-11-27
**Status**: accepted (beta scope)
**Deciders**: owner (selected "keep fail-closed + explicit no-L2 claim")

## Context

`docs/BETA_GAPS.md` B-08 records that no Docker daemon is available. The Docker
backend (`src/agency/security/sandbox/manager.py:93-115`) is the only real
isolation design; the PROCESS backend is explicitly for trusted code
(`src/agency/security/sandbox/process.py:22-31`) and inherits the host
environment and writable workspace. Windows JobObjects/restricted tokens share
the user profile and cannot hide that user's files or secrets.

## Decision

For beta we keep `create_sandbox` fail-closed for non-DOCKER backends and make
the "no L2 / no hostile-code" claim explicit in documentation and gate output.
We do not implement a Windows sandbox emulation and do not claim process
isolation as a security boundary.

## Alternatives Considered

- **Restricted process backend**: reduces accident radius, still not a boundary;
  rejected as misleading (YAGNI).
- **Block beta until Docker**: rejected; beta must not expose hostile-code paths.

## Consequences

Positive: no false security claim; smallest code change; beta can proceed with
deterministic, trusted local jobs only.
Negative/risk: hostile-code tools stay unavailable; L2 claims are impossible on
this host. Mitigation: keep every sandbox-exec path fail-closed and document the
limitation at every call site.
