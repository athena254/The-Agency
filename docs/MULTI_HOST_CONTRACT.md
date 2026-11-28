# Multi-host contract — plan only

Status: preparation contract, not activation. This document describes how an
owner-supplied description of independent hosts is validated and turned into a
deterministic *plan*. It does not deploy hosts, prove resilience, or claim peer
authority. Launch execution is refused in this slice.

## What exists

`src/agency/consensus/multi_host_contract.py` is pure, dependency-free Python
apart from the repo's existing canonical validators (`agency.peers.canonical`).
It imports no process launcher, no socket library and no HTTP client. It makes
no network calls.

## Validated model

`build_config(...)` accepts these owner-supplied values and returns a frozen
`MultiHostConfig`:

| Field | Rule |
| --- | --- |
| `label`, `chain_id` | non-empty bounded strings, no control characters |
| `genesis_digest` | lowercase 64-hex digest; the pinned genesis identity |
| `transport_auth_required` | must be exactly `True` — unauthenticated transport fails closed |
| `max_clock_skew_seconds` | integer in `[1, 300]`, inclusive |
| `peers` | at least two `PeerInput` records |

Each peer carries:

- `peer_id`: the repo's closed `peer_[0-9a-f]{32}` format, distinct across peers.
- `address`: a loopback or non-loopback IP literal with a port. Parsed with
  `ipaddress`; unspecified and multicast addresses are rejected; hostnames are
  rejected because no DNS lookup is performed. IPv6 stays bracketed in the
  advertised `tcp://host:port` form. Loopback status is *derived*, never a claim.
- `key_path` and `store_path`: absolute paths, each unique across the whole
  configuration, with no key/store overlap. Paths are compared after slash
  normalization and case folding, so `a/../b` and `A/B` aliases cannot smuggle
  a second identity onto one path.

Ambiguous configurations raise `MultiHostContractError`. A duplicate peer id,
duplicate advertised address, shared key path, shared store path, key/store
collision, relative path, missing transport authentication, malformed digest,
or out-of-bounds clock skew all fail closed.

## Deterministic planner

`plan_launch(config, target_peer_id)` returns a frozen `LaunchPlan` with a
stable `argv` for one target host:

- the launcher token, target peer id, advertised address, that host's own key
  and store paths, the genesis digest, required transport auth, the clock-skew
  bound, and a sorted `peer_id@tcp://host:port` list of the *other* hosts;
- the target is excluded from its own persistent-peer list;
- `command()` renders the same argv every time via `shlex.join`.

The launcher token is a plan label, not a claim that an installed executable
accepts these flags. The planner emits strings; it never runs them.

## Refusal to execute

`execute_launch(config, target_peer_id)` always raises `ExecutionRefused` with
`EXECUTION_REFUSED`. No subprocess, socket or HTTP call can occur through this
module. Planning a command is not launching a host.

## Honest caveats

Every config and plan carries `NOT_PROVED`:

- independent-host resilience
- Byzantine fault tolerance
- quorum proof
- finality proof
- host-independent authority
- transport deployment
- production readiness

`plan_only` is always `True` and no report contains a `resilience_proven`
claim. A valid config says only that an owner description is unambiguous; it
says nothing about key provisioning, deployed nodes, certificates, committed
blocks, or observed behaviour.

## Verification

```text
.venv/Scripts/pytest.exe -q tests/test_multi_host_contract.py
.venv/Scripts/ruff.exe check src/agency/consensus/multi_host_contract.py tests/test_multi_host_contract.py
.venv/Scripts/ruff.exe format --check src/agency/consensus/multi_host_contract.py tests/test_multi_host_contract.py
.venv/Scripts/mypy.exe src/agency/consensus/multi_host_contract.py
```
