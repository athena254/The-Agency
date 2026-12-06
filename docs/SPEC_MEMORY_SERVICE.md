# The Agency memory service specification

- Status: Implemented as AMS in `src/agency/memory/service/` and the default memory backend; SMS has been removed. Originally inspected November 28, 2026 against local `68be516`.
- Audience: The engineer or coding agent implementing the Agency's default memory service.
- Outcome: A human or authorized agent can recall an old decision, see its source, and recover the last verified project checkpoint from a new conversation. The system keeps real Markdown files and respects private and shared workspace boundaries.

## 1. Decision and scope

Evolve the existing **Sovereign Mind System (SMS)** into the Agency's one default memory service. Use SQLite on the Agency host, with FTS5, a Markdown import and export layer, and optional local embeddings. Humans, Butler, Mission Control, Forge, and connected agents use the same authorized service. Remote clients use the Agency API and their own identities. They do not mount or open the database. Keep SQLite on a local disk. Several humans and agent clients can use one Agency host. Consider PostgreSQL behind the same service contract when measured write contention or a requirement for several active service hosts warrants it. Leave Honcho off by default. Adding an external memory backend is outside this implementation. [SQLite WAL](https://www.sqlite.org/wal.html) · [Existing memory factory](../src/agency/memory/factory.py)

Preserve **human-maintained Markdown** and **Agency-generated Markdown**. For registered human documents the file is authoritative for its content. For a memory created by Agency, the current approved SQLite revision is authoritative and the service materializes a Markdown file. Users can export a copy, edit it in their own editor, and reimport through an explicit, version-checked operation. Use one retrieval policy across both kinds. Additional metadata systems, independently writable mirrors, and continuous bidirectional sync are outside the first release.

Build the smallest complete release first. Prove permission-scoped search, old-turn recall, one project decision and one verified Forge checkpoint, and a Markdown export/import round trip. Reuse existing SQLite, owner authentication, thread storage, audit and evidence stores, and the React UI. The rest of this spec defines compatible extensions. Every new slice requires a passing integration test before it becomes available in the UI.

## 2. Findings that drive the design

| Current behavior | Consequence and implementation decision |
| --- | --- |
| Butler's owner turn assembles committed messages with `local_only=True`. Its context uses a recent window and a clipped extractive summary. The old decision can survive in the transcript but disappear from the prompt. | Preserve the fast context window. Add permission-scoped older-message retrieval tied to exact transcript IDs and verified project records. [Butler owner turn](../src/agency/butler/service.py#L668) · [Context assembly](../src/agency/butler/context.py#L106) |
| The pilot launches an in-memory orchestrator store. Opt-in memory tools use a separate persistent store. The current Memories observation reads `list_all` and global count from the orchestrator. | Route the tools and Memories view through one persistent service. Scope before lookup, ranking and counts. Keep the broad local observation path out of shared access. [Pilot launcher](../src/agency/prototype/pilot_launcher.py#L680) · [Memory observation](../src/agency/prototype/observe.py#L435) |
| The principal-bound memory tool derives its bucket from owner, transport and subject. General retrieval uses vectors first and falls back to keyword only for an empty candidate set. Current vector lookup reads all embedded rows and filters in Python. | Preserve legacy private scope. Add workspace/resource authorization and SQL-level filtering. Always run lexical retrieval for user recall and give exact identifiers their own match path. [Principal scope](../src/agency/memory/sms/scope.py) · [Vector lookup](../src/agency/memory/sms/store.py#L458) · [Retrieval](../src/agency/memory/sms/retrieval.py#L100) |
| GBrain's file-backed knowledge is canonical in Markdown and searchable through derived indexes. Its receipts, revision history and withdrawal state still require separate backup. Honcho learns representations from sessions and peers. | Use Markdown for durable readable knowledge and SQLite for policy, versions, and derived indexing. Model-derived observations can become proposals with sources. No external deriver is needed for core recall. [GBrain system of record](https://github.com/garrytan/gbrain/blob/master/docs/architecture/system-of-record.md) · [Honcho architecture](https://github.com/plastic-labs/honcho/blob/main/docs/v3/documentation/core-concepts/architecture.mdx) |
| Forge binds a report digest to a job and accepted contract. Some owner records call the job's `artifact_sha256` a `candidate_sha`, but the job value is derived from report JSON and contract fields. | Keep candidate Git identity, evidence digest, and contract digest distinct. Only surface a verified checkpoint when Forge can resolve the actual candidate and matching evidence. [Forge verdict](../src/agency/forge/orchestration.py#L907) · [Forge record projection](../src/agency/prototype/forge_records_api.py) |

## 3. Data ownership and flows

```mermaid
flowchart LR
  Actors[Butler / Mission Control / Connected agents] --> API[Agency memory service]
  API --> Auth[Workspace and resource authorization]
  Auth --> Recall[Recall, cite and manage]
  Recall --> SMS[SQLite revisions and index]
  Notes[Registered human Markdown] --> Import[Explicit import or approved sync]
  Import --> SMS
  SMS --> Outbox[Durable Markdown projection queue]
  Outbox --> Files[Readable Markdown files and exports]
  SMS --> Sources[Recheck source and evidence IDs]
  Sources --> SourcesOfTruth[Threads / Forge / Evidence stores]
```

| Record type | Authority and examples | How it appears in memory |
| --- | --- | --- |
| **Registered Markdown** | An approved source root or pinned repository path. Examples are ADRs, project notes, runbooks, and user-maintained memory notes. | Snapshot and index a permitted revision. Give citations its document ID, version or commit, and heading or line span. |
| **Decision, fact, preference, constraint** | Current approved SMS revision. Examples are deployment region, a UX constraint, or a preference confirmed by the human. | Durable note and real `.md` file. A later change supersedes the older note with attribution. |
| **Conversation** | Existing thread store. Messages keep real authors, scopes, and order. | Index bounded spans of eligible committed turns. Link back to the original thread and message. Only create durable facts from them through the memory proposal flow. |
| **Work checkpoint or evidence** | Forge, task or evidence service. Examples are scope, base/candidate Git identity, accepted verification report, approval state, and lease state. | Keep a typed reference and a safe summary for discovery. Verify each referenced record through the source before use. |

An SMS record referenced from a shared thread keeps its own permissions. An imported note inherits the source's registered scope or a stricter one. A revision, filename, inferred memory, export, or Markdown frontmatter never confers authority to widen that scope. Source and checkpoint references carry identifiers only. If the source is private, missing, withdrawn, or unreadable to the caller, omit its content and use the ordinary scoped missing-resource response.

## 4. Identity and record model

### 4.1 Scope service

Create a server-owned `MemoryScope` at the admission boundary from the authenticated `principal_id`, principal kind, authorized `workspace_id`, and optional authorized thread, project, and run. Legacy single-owner mode creates one private workspace binding per verified installation. Reuse workspace membership and resource policy, including `scope_visible` and `require_resource` where present. Preserve legacy transport-separated owner buckets until the server has verified that two identities belong to the same human. A connector can only query scopes and source types covered by its active grant. The model provides a query and harmless filters. Identity, scope, and write authority come from the server. [Workspace policy](../src/agency/prototype/workspaces_api.py)

Support `private`, `thread`, `project`, and `workspace` visibility. A person can read private content they own, a thread member can read eligible thread records, and project or workspace members can read granted records. Delegate only the records selected for an assignment within its grant. Expose search, counts, source previews, citations, download and export through the same authorization service. Recheck every resource and source reference at read or injection time, including after a membership revocation. Keep request and cache keys separated by principal and workspace. A direct path to SQLite or an exported directory is reserved for the installation operator.

### 4.2 Minimum persistent schema

| Entity | Required fields and invariants |
| --- | --- |
| `memory_record` | Stable opaque ID, workspace, owner, visibility, optional thread/project, kind, source authority (`markdown` or `sms`), current revision, lifecycle (`proposed`, `active`, `superseded`, `withdrawn`), created/updated timestamps. Legacy `agent_id`, tier and importance can be preserved as metadata. |
| `memory_revision` | Record ID and monotonically increasing revision, title, Markdown body or indexed snapshot, source manifest ID, typed provenance references, actor, event timestamp, canonical content hash, and optional `supersedes`. Update current pointer with expected-revision check. Preserve attributable history within retention. |
| `memory_source` | Stable registered source ID, workspace, visibility, root/repo trust policy, origin, tracked version/digest, last import/checkpoint cursor, and status. Store local paths internally. Use stable public references in UI and API output. |
| `memory_chunk` | Record revision or source revision, position, heading path, and UTF-8 text span, tokenizer/index version and optional embedding with model ID/dimensions. Indexed chunks are disposable. Only active, authorized revisions may be retrieved. |
| `memory_identifier` | Exact normalized ticket ID, file path, checksum, SHA, or checkpoint ID with a reference to the indexed revision. Normalize knowing the source type. Preserve case for case-sensitive paths and compare hashes case-insensitively. |
| `memory_projection_event` | Event ID, record ID, revision, operation, destination ID, expected digest/previous digest, retry state and safe failure code. Write in the same transaction as the record change. |
| `memory_tombstone` | Record/source ID, withdrawal revision/time, actor and minimal safe provenance. Blocks stale imports, caches, and reindex from reviving removed content. Retains no body after purge. |

Add indexes for workspace and visibility, current revision, source reference, exact identifier, and export state. Include resource visibility in SQL before selecting any candidate. Record and audit access outcomes with IDs and counts. Avoid logging query bodies, note content, absolute paths of private sources, or secrets. Apply idempotency to mutations using `(workspace, principal, operation, request_id)` and payload hash. Exact replay returns the recorded result. A changed payload with the same request ID conflicts.

## 5. Markdown contract

### 5.1 Files and state

Use a configured local state directory outside repository worktrees, with an installation-owned root such as `data/memory/markdown/`. Use IDs encoded in a fixed safe alphabet as path components. Keep generated files below `workspaces/<workspace_id>/records/<record_id>.md`. Use IDs for filenames so renaming a title keeps the link stable. Configure the managed root with a dedicated writer. Humans edit exported copies or registered human-maintained sources. Store reshareable or tracked source roots as explicit registrations. Keep the managed memory directory outside default Git sync. Export to a separately approved location when the human wants a reviewed bundle in Git. The normal service does not make Git commits or push content.

A generated file is UTF-8 with LF and deterministic frontmatter. Use safe parsing with a closed schema. Put the full human-readable title and body in Markdown. Citations use safe source references. Control fields are checked against the server or signed/exported manifest during import. A body edit cannot change the owner, visibility, permissions, verification verdict, or linked authoritative artifact.

```markdown
---
schema: agency-memory/v1
id: mem_39d842
workspace_id: ws_agency
revision: 3
kind: decision
visibility: project
title: Artifact storage decision
updated_at: '2026-11-28T13:40:00Z'
sources:
  - kind: message
    id: msg_842
---

# Artifact storage decision

Use the existing object store for the pilot.

## Rationale

It meets the pilot retention and access requirements in the linked discussion.
```

Keep the revision, LF canonical bytes, and SHA-256 in the export manifest or projection metadata. Do not embed a checksum of the whole file inside that same file. The example uses ordinary YAML syntax. Use an existing safe YAML library if parsing is required. Validate sizes, UTF-8, frontmatter structure, ref counts and field lengths before indexing. Reject duplicate keys, custom tags and unexpected control fields. Render Markdown with raw HTML disabled or sanitized through existing UI behavior. Treat imports and recalled text as untrusted content. Avoid following symlinks, junctions, reparse points, untrusted Git settings, or includes outside the approved root.

### 5.2 Generated files and edits

1. A service write changes the SQLite record, current revision, index, and outbox in one transaction. Return the saved revision plus `markdown_status=pending|ready|conflict|failed`. Read-after-write through the service uses SQLite while a file is pending.
2. One managed projector owns each destination root. Process committed events by record/revision order. Prepare a temporary file on the same filesystem and flush it. Take a short publication lock shared with service-side withdrawal and revision changes. Recheck the current revision, tombstone and destination permission under that lock. Compare the current file's digest with the last known projection and atomically replace the target if current. Follow the platform's durable flush behavior and run idempotent startup reconciliation. After the rename, record the published digest and revision. A restart between rename and acknowledgement identifies the identical current bytes as already published. [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html) · [Python file replacement](https://docs.python.org/3/library/os.html#os.replace)
3. If the file changed externally, preserve the edit and mark **Conflict**. Do not overwrite it silently. Offer **Compare and import** or **Restore managed copy** through an authorized action. Compare starts with the expected base revision and approved metadata. Apply the body as a new SMS revision after authorization and compare-and-set. Conflicts return the current revision and retain both versions for review. A conflict artifact inherits the tighter applicable storage ACL and purge policy.
4. On visibility narrowing, expiration, or withdrawal, exclude the record and its index entries in the service immediately and queue physical file cleanup. In managed roots keep restricted files under verified OS access controls. Block export replay or direct views of a withdrawn revision even if cleanup is waiting. If a stale file cannot be safely removed, expose cleanup pending to the operator. Previously exported copies follow their destination's retention policy and require an explicit cleanup receipt when managed. Preserve a tombstone to stop reimport of obsolete content.

### 5.3 Registered sources and portability

- On registration, a human with the right workspace authority picks a root or repository, visibility, include paths and allowed file types. First implementation accepts `.md` files and explicit reindex requests. Index only an approved root, and report preview counts and errors scoped to that root. Inspect symlinks and resolved paths on every ingestion. Credentials or environment files are excluded. No auto-import from arbitrary agent worktrees, homes, or repositories.
- For a file-backed source, import using a content hash and a stable document reference with a version or commit. Unchanged bytes are a no-op. A validated rename preserves identity when provable. Otherwise treat it as a replacement with explicit mapping. Keep the last successful revision visible with a stale warning when refresh fails. Infer source removal only after a complete authoritative scan or explicit withdrawal. An unreachable root never implies removal. Use a tombstone so an imported backup cannot revive withdrawn content. Rebuild indexes without reissuing grants.
- Export real Markdown plus a scoped manifest listing record IDs, kinds, origin, revisions, visibility, digests, and bounded source references. Use only the caller's current permissions. Preview what will be exported. Import a bundle as a proposed or explicitly approved collection in a chosen target workspace. Reject references outside the target's scope. Preserve display provenance with ID remapping on collision. A bundle does not restore secrets, permissions, task state, evidence, deleted content, or release authority. Restore those from their own trusted backup if needed. [GBrain recovery boundaries](https://github.com/garrytan/gbrain/blob/master/docs/architecture/system-of-record.md)

## 6. Recall and knowledge creation

### 6.1 Retrieval order

1. Resolve authorized scope and eligible sources before any content retrieval. Support explicit thread or project selection. Default private conversations to authorized local history and deliberate same-project context. A cross-workspace lookup requires a separate authorized selection.
2. Preserve recent committed messages and the existing bounded summary for conversational continuity. Index older messages without changing the original content. Use original member and author identity in citations where allowed. Add a scoped keyword search over those indexed turns when the current query refers to older decisions, earlier work, or an explicit ID. During lagging indexing, use a bounded authorized keyword scan of the source and report degraded availability rather than widening scope.
3. Query the exact identifier table and FTS5 for every search. Index headings and identifiers alongside prose. Chunk Markdown by heading, then paragraphs, retaining heading path and original span. Start with up to 400 tokens per chunk, minimal overlap for long prose, and keep code blocks or tables intact where feasible. Query syntax built by the service treats external input as text. Rank authorized exact matches first. Merge lexical and optional vector candidates with reciprocal rank fusion, starting with 30 candidates per lane and a constant of 60. Apply documented tie-breakers for current revision, provenance and semantic relevance. Deduplicate by source revision and overlapping span. No broad similarity result should displace a valid exact-ID hit. FTS5 rank can reflect its whole indexed corpus. Keep raw scores internal. Use workspace-partitioned indexes or authorization-local scoring if strict ranking independence is required and test that property. [SQLite FTS5 ranking and integrity](https://www.sqlite.org/fts5.html) · [GBrain engine design](https://github.com/garrytan/gbrain/blob/master/docs/ENGINES.md)
4. Default to lexical-only for the initial deployment. If local embeddings are enabled, pin model and dimension, index asynchronously under the same permissions, exclude version mismatches, and keep search functioning during backfill, timeout or failure. Vector retrieval must apply authorization in the database before loading candidate bodies or vectors. Move to a new vector index or SQL backend only when benchmarks show that the bounded implementation has reached a measured limit.
5. Revalidate live provenance before prompt injection and snapshots. Return a bounded set of source snippets and typed references. Start with at most eight citations and a 2,000-token retrieved-memory budget reserved separately from the recent conversation window. Start with the minimum text needed to support a claim. If none of the allowed snippets are relevant, return **No relevant memory found**. If a source is stale or conflicting, mark that fact. Update access statistics for items returned or injected, separate from access policy and retention.

### 6.2 What becomes durable

- Explicit memory comes from an authenticated user's save or an approved rule. Examples are **Save as decision**, **Remember preference**, or **Record verified checkpoint** with permissions. Include source IDs and provenance. Treat dates and claims as data and preserve conflicting candidates for review.
- Agent suggestions require a source and are saved as `proposed` in the eligible scope. Active project memory changes through a human review or a narrowly approved deterministic producer. Ordinary assistant output, a reported belief, a tool result, and inferred personal details do not automatically become durable facts. Limit deduplication to equivalent records within the same scope. A correction creates a new revision or superseding record and removes the old active version from ordinary retrieval.
- Verified work comes from the task or Forge evidence store. Write the memory reference after the source record commits, using its stable event/receipt ID and a durable ingestion cursor. A replay contributes one projection. A search result cannot authorize execution, approvals, release, or escalation.

## 7. Butler, Forge, agents, and UI integration

| Surface | Change and acceptance condition |
| --- | --- |
| Butler and owner pilot | Inject the same memory service into the pilot, Butler, and observation views. Preserve historical gates and owner-scoped tool opt-in. Keep deterministic local history if memory is unavailable. New thread can recall an approved same-project decision with its source and link. [Pilot admission](../src/agency/admission/service.py) · [Butler service](../src/agency/butler/service.py) |
| Internal and external agents | Project authorized snippets into run context and offer scoped `memory_query` and `memory_propose` only when permitted. Constrain a handoff to explicit source references within the assignment. Re-authorize at consumption and keep private context out of shared runs. Externally connected agents use their existing scoped machine identity and a separately granted memory read/propose capability. [Memory tool entry point](../src/agency/tools/builtin/memory.py) · [Agent intake boundary](../src/agency/prototype/agent_intake_api.py) |
| Forge and Blacksmith | Index a safe record of approved scope, acceptance IDs, work order, base commit, actual candidate commit/tree digest, verification report ID/digest, last status, actual worker and evidence reference. Never relabel a report digest as a Git SHA. To resume, resolve the job in Forge, re-read status and permissions, validate the candidate and fresh-verdict binding, and acquire the normal fenced claim. Use Forge's existing reconciliation for uncertain attempts and preserve human approval boundaries. If candidate or evidence cannot be verified, display **Checkpoint unavailable**. [Blacksmith orchestration](../src/agency/forge/orchestration.py) |
| Mission Control | Replace the raw store listing with scope-aware **Search**, **Decisions**, **Documents**, **Checkpoints**, and **Proposals** filters in Memories. Show type, source, scope, last updated, and **Markdown ready / Pending / Conflict**. For eligible rows offer source view, pin, correct, forget, and download. Link to a proposal queue and export preview. Agents → Capabilities → Memory uses the same projections for permitted scopes and recent access. [Console specification](ui-spec.md) |

Use a shared application service for `search`, `get`, `list`, `propose`, `approve`, `revise`, `withdraw`, `register_source`, `sync_source`, `export`, and `import`. Expose an owner-scoped `/api/pilot/memory` route family for search, detail, and mutations when enabled. In shared mode use the existing authenticated workspace boundary over the same service. Keep legacy entry points unchanged until verified callers have switched to the scoped seams. Use typed result envelopes with `record_id`, revision, kind, title, snippet, source references, scope label, freshness, and available actions. Restrict exposed paths to safe links. Mutations require request ID and expected revision where applicable. Use opaque and scope-bound list cursors. Keep raw DB credentials, filesystem paths, and internal evidence outside browser and agent responses.

| First owner route under `/api/pilot/memory` | Contract |
| --- | --- |
| `POST /search` | Body `{query, scope_filter?, kind?, limit?, cursor?}`. The service resolves scope and returns `{items, next_cursor, retrieval_status}`. Search input is kept out of URL parameters. |
| `GET /records/{id}` | Authorized current revision and action list. Superseded or withdrawn revisions use a separate permission-checked history path. |
| `POST /proposals` | `{request_id, kind, title, body_md, source_refs, target_scope?}`. Server validates the requested target and creates one proposal. Only permitted callers can publish via the separate review action. |
| `POST /records/{id}/approve`, `/revise`, `/withdraw` | Request ID, expected revision, and operation-specific data. Use `409` for version/content conflict and the normal scoped missing-resource response for denied record IDs. Return the committed revision and Markdown publication state. |
| `GET /records/{id}/markdown` | Authorized real Markdown download for a verified current revision. Expose projection lag separately. Reauthorize download even when the UI previously displayed the link. |
| `POST /imports/preview`, `/imports/apply`, `/exports` | Preview scope and conflicts before applying. Apply an expected preview hash and revisions, checking fresh permissions. Export returns an authorized bundle or a durable export job reference. |

## 8. Retention, resilience, and rollout

- Separate hot/cold cache aging from retention. A demoted record can remain searchable by relevance. Configure a retention policy per source/record kind. Expiration or forgetting first blocks read, retrieval, snippets, counts, vectors and exports. Then purge eligible file projections, index material and older bodies. Be explicit when an original transcript, an audit record, a backup, or an unmanaged export has a separate policy. Apply tombstones during every index rebuild. Never restore application access from a stale backup without reconciling withdrawals.
- Use the Agency's backup policy to preserve active SQLite state, withdrawal ledger, source registrations, and managed Markdown. Use SQLite's online backup API or documented consistent snapshot rather than copying a live WAL database file by itself. Rebuild the FTS index from current authorized revisions/source manifests and run integrity checks after restore. Recover files from SQLite projections when files are lost. Restore independently registered Markdown from its own recovery source. On a failover deployment keep the private filesystem projection anchored to one authoritative publisher. [SQLite backup](https://sqlite.org/backup.html) · [FTS5 rebuild](https://www.sqlite.org/fts5.html)
- Before migration back up existing databases and inventory the legacy agent, transport and pilot buckets. Add schema in place and backfill idempotently, keeping old IDs as aliases only when authorization can be proven. Leave unmapped records private and inaccessible to shared retrieval. Keep pilot tool stores and legacy/global histories visibly distinct during migration. Compare new reads with safe old results, enable scoped UI and tools, then retire broad memory endpoints for shared callers. Roll back by disabling new writers/readers and preserving new revisions for export or recovery. Never fall back to a wider scope.
- Add health/readiness for database, FTS, index watermark, projection queue age, conflict count, and source reachability. Emit scoped diagnostics with codes and durations. Use a deadline and bounded candidate counts. A provider outage leaves lexical recall available. Filesystem errors cannot hide that a DB write committed, and cannot report Markdown ready before publication. For side effects that span a source store and memory, use idempotent events and recoverable cursors.

## 9. Implementation order and done checks

| Stage | Build | Required evidence |
| --- | --- | --- |
| **1. One scoped service** | Add scoping and schema, wire the pilot's tool and observe paths to the same store, and preserve the private legacy path. | Write via an allowed agent and read it in Mission Control. Revoke access and verify zero content, counts or citations across search, get, export and agent context. Reopen the service and verify persistence without a backend dependency. |
| **2. Recall and Forge references** | Index authorized older turns and records. Add exact-ID/BM25 ranking and source links. Implement verified checkpoint projection from actual Forge records. | Reproduce and fix the old `BRIDGE-314` and exact `AG-9413` cases. Ask from a different thread inside the same project and verify original citations. Verify a wrong project, stale lease, missing candidate, mismatched report digest and superseded decision. |
| **3. Markdown and lifecycle** | Add registered-source import, durable export projection, explicit edit import, and withdrawals. | Import and export actual `.md` files and reindex from a clean derived index. Kill before rename and after rename/before acknowledgement. Verify one revision wins, path escape is refused, different edits are preserved on conflict, and deleted content cannot reappear after retries or restore. Exercise Windows and Linux path behavior. |
| **4. Agent collaboration and UI** | Project scope-limited context into one external-agent handoff, add user review and forget controls, and qualify the shared deployment. | One named human and two independently provisioned clients in different scopes. Prove no leakage through results, counts, off-thread context, source hints, stale cache or exports. Ask Blacksmith to continue from approved evidence and test a blocked resume when evidence is missing. |
| **5. Optional ranking enhancements** | Evaluate local embeddings and tune ranking against a frozen baseline. | Hybrid ranking improves recall on paraphrases and preserves the exact-ID and zero-leak cases. Compare with lexical only under the same provider, source access and context budget. Keep the default lexical if the gain does not justify the added latency, cost or operating work. |

Use committed synthetic fixtures for correctness and a reviewed redacted set for an operational benchmark. Include exact IDs and paths, paraphrases, early decisions in long transcripts, competing or corrected preferences, sources in more than one language, missing evidence, archived and deleted content, and same names in two workspaces. Log `Recall@5`, source-link accuracy, obsolete-result rate, p95 latency, and scope violations without recording content. Release gates are zero scope violations, full recall of the required exact and verified-checkpoint fixtures, and no superseded/tombstoned result returned as current. Record a p95 baseline for a 10,000-document single-host fixture, then set the latency budget based on the measured machine. Re-run the suite after index, ACL, or ranking changes.

First end-to-end acceptance scenario: A human records a decision in Markdown, Butler ingests it under Project A, Forge records a verified build checkpoint, and an authorized Hermes instance asks from a new thread why the decision was made and where to resume. The response cites the original Markdown and links to the actual Forge evidence. Mission Control shows the same facts and real Markdown files. Repeat from Project B and then after revocation. Both denied lookups return no private context. Interrupt the projection worker between file replacement and acknowledgement, restart it, and verify the same file revision is present once.
