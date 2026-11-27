# CometBFT local staging — SINGLE-HOST STAGING (not peer authority)

Status label: **SINGLE-HOST STAGING**. This is one machine, loopback transport,
generated throwaway keys. It demonstrates that the pinned CometBFT binary, four
separate nodes and the deterministic Agency ABCI application actually commit
blocks and agree on application state. It proves **no** host-independent
resilience, Byzantine tolerance, quorum/finality authority or production
readiness. It does not enable any consequential API route.

## 1. Build and verify the pinned binary

Commands run in this worktree (Go 1.27.4, `GOBIN=C:\Users\PC\go\bin`):

```bash
go install github.com/cometbft/cometbft/cmd/cometbft@v0.38.26
C:/Users/PC/go/bin/cometbft.exe version
sha256sum C:/Users/PC/go/bin/cometbft.exe
```

Exact output:

```
go: downloading github.com/cometbft/cometbft v0.38.26
GO_INSTALL_RC=0
0.38.26
VERSION_RC=0
5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7 *C:/Users/PC/go/bin/cometbft.exe
```

The digest is specific to this local build. An older binary at
`C:/Users/PC/agency-tools/bin/cometbft.exe` (from earlier Slice C evidence)
has digest `d7e7d47eae03d6318c5dde83a96af411dbbacc8b0505b501efe0375ee393535c`
and is **not** the binary staged here. The runner refuses any binary whose
SHA-256 differs from the `--digest` argument.

## 2. Verify mode (no process launched)

```bash
.venv/Scripts/python.exe scripts/local_cometbft_staging.py --verify \
  --binary C:/Users/PC/go/bin/cometbft.exe \
  --digest 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7
```

Exact output (`rc=0`):

```
SINGLE-HOST STAGING verify: PASS
  binary: C:\Users\PC\go\bin\cometbft.exe
  version: 0.38.26 (pinned 0.38.26)
  sha256: 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7
```

Honest failures were exercised too (`rc=1` each):

```
SINGLE-HOST STAGING verify: FAIL: cometbft binary digest mismatch: expected 0000000000000000000000000000000000000000000000000000000000000000, found 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7
SINGLE-HOST STAGING verify: FAIL: --binary does not exist: 'C:\\Users\\PC\\go\\bin\\cometbft_missing.exe'
```

## 3. Full single-host staging run

```bash
.venv/Scripts/python.exe scripts/local_cometbft_staging.py \
  --binary C:/Users/PC/go/bin/cometbft.exe \
  --digest 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7 \
  --output D:/agency-staging/single-host-20261127T235200 --whole-timeout 300
```

Exact output (`rc=0`):

```
PASS single-host-staging: D:\agency-staging\single-host-20261127T235200\report.json
  version: passed (0.5s) ok
  genesis: passed (0.1s) ok
  testnet: passed (1.0s) ok
  hosts: passed (0.0s) ok
  start4: passed (9.9s) ok
  verify_state: passed (46.6s) ok
  min_committed_height: 3
  committed_app_hash: 45eda689141fc1824ce6121df1a8fb8eba2ad85ba037536ba157ffba917429b6
  binary_sha256: 5c6e872c9077f2b85802f88b93456e32f5ff09d2e9c3cdcb6e318badea29efb7
  cleanup_confirmed: True
```

Report: `D:/agency-staging/single-host-20261127T235200/report.json`
(schema `agency.consensus.local_cometbft_staging_report/v1`). Key fields:

- four distinct CometBFT node IDs and four distinct validator public keys,
  equal CometBFT power; homes `node0`..`node3`, each with its own keys;
- strict Agency genesis `agency-genesis.json`: 4 distinct Ed25519 fingerprints,
  equal `voting_power=7`, digest
  `5f6d441d9eaa96137bb210f00b74364acd48ec450d60912dc5f51fd3f2bb1f7f`,
  membership root `3be8fa431f8936c31ce9e871d80c9375d836c60b951180e9148a8c8c11b69a00`;
- loopback persistent peers, three per node (self excluded), all `127.0.0.1`;
- all four peers at height 4; block 4 header app hash (app hash after block 3)
  identical on all four peers and equal to
  `45eda689141fc1824ce6121df1a8fb8eba2ad85ba037536ba157ffba917429b6`;
- an independent replay of blocks 1..3 from each peer's RPC through a fresh
  `AgencyApplication`/`LatticeAppState` reproduced that digest on all four peers
  (`replay[].match = true`);
- live ABCI `Query` on each peer matched the header app hash at its own height;
- cleanup: `terminated=[node0,node1,node2,node3]`, `hosts_stopped=4`,
  `errors=[]`, `confirmed_stopped=true`. Exit codes were `1` for each node —
  Windows `terminate()` maps to 1; the processes were confirmed gone.

Independent post-run check (no process and no port left behind):

```
PROCESS_HITS= 0
FREE_PORTS= [60953, 60954, 60955, 60956, 60957, 60958, 60959, 60960, 60961, 60962, 60963, 60964]
OCCUPIED_PORTS= []
```

## 4. Test-driven development and checks

RED was confirmed first: the new test file failed at collection for all 15
hermetic tests with `FileNotFoundError: ... scripts\local_cometbft_staging.py`
(the intended reason — the module did not exist). After implementation:

```
15 passed, 1 skipped in 3.44s
All checks passed!
2 files already formatted
```

Commands: `.venv/Scripts/pytest.exe -q tests/test_cometbft_live_staging.py`,
`.venv/Scripts/ruff.exe check scripts/local_cometbft_staging.py tests/test_cometbft_live_staging.py`,
`.venv/Scripts/ruff.exe format --check ...` (both files). The single skip is
the live test without its opt-in environment variables. No files outside the
three assigned paths were edited; nothing was committed.

## 5. Known behaviour and remaining risk

- A gated live pytest run (`AGENCY_LIVE_STAGING=1`,
  `AGENCY_LIVE_COMETBFT`, `AGENCY_LIVE_COMETBFT_SHA256`) exposed a transient:
  `AgencyApplication.info()` reads the state root after `FinalizeBlock` but
  `last_block_height` only advances on `Commit`, so a query can briefly pair
  height H with the root of H+1; `/commit` at H+1 can likewise race the block
  store. The runner now retries both transients instead of failing on them.
  That gated live pytest path was **not** re-run to completion after this
  hardening; the direct end-to-end PASS above, the lint checks and the 15-test
  hermetic suite were all run in this session. Treat the gated pytest path as
  unverified after the last one-line change.
- The digest pins a local build, not an upstream release checksum. Rebuild on
  another host and the digest changes; record the new digest before use.
- Every run generates fresh throwaway Ed25519 keys in a new output directory;
  the runner refuses a non-empty `--output` and never erases key state. Reports
  are sanitized (no private keys or key-file names).
- Single host and one admin domain: a compromise or outage there affects all
  four "peers". No real PKI, independent hosts, packet-level partition,
  Byzantine behaviour, live user probe or `POST /v1/agents` enablement is
  claimed. Those remain separate, owner-gated decisions.
