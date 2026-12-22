# AMS memory and relationship operations

The original audit in [AMS_MEMORY_REVIEW.md](AMS_MEMORY_REVIEW.md) describes the checkout before these changes. This guide describes the implementation.

## Storage and recall

On initialization, AMS creates the relationship tables and invalidation trigger in its existing SQLite database. The adapter also installs a trigger to clear an obsolete embedding when a record changes. Back up the SQLite database before deploying. The original audit probes are historical observations, not expected results after the fix.

Legacy writes use one transaction for the active revision, search indexes, publication event and legacy metadata. Existing notes retain their record ID. A conflicting edit raises MemoryConflictError. Re-read before deciding whether to retry. Markdown delivery remains asynchronous and retryable.

Text search returns active results, with exact identifiers first. Use next_cursor with unchanged search parameters for subsequent pages. A missing identifier yields no results. Reviewers can still inspect proposals through the record and listing methods. Agent context caps the serialized items at 2,000 UTF-8 bytes, a conservative proxy for its 2,000-token allowance.

The adapter can retrieve native notes within the same authorized workspace. A legacy agent ID maps to a synthetic workspace. This does not grant access to a human workspace. Vector ranking scans stored embeddings within the requested agent scope. Native records without embeddings remain searchable by text.

## Configure Jina and backfill

Use the project root .env for all Agency keys. Set AGENCY_MEMORY_EMBEDDER to jina and JINA_API_KEY to the provider key in that file. Keep .env out of Git. The .env.example file has placeholders only. Existing process environment values take precedence. Restart long-running services after changing configuration or application code.

The orchestrator and admission service pass default_embedder() to the AMS adapter. In Jina mode this sends new adapter note text and semantic queries to api.jina.ai, using jina-embeddings-v5-omni-small with retrieval.passage and retrieval.query respectively. The adapter masks known credential patterns, contact patterns and common environment secrets before transmission. This is not full anonymization. Jina usage may incur charges. Only text is sent. There is no image ingestion path in AMS. The local mode uses sentence-transformers when installed and otherwise falls back to lexical search.

To embed existing active adapter notes, run the following from the project root in PowerShell.

~~~powershell
.venv/Scripts/agency.exe memory backfill-jina --batch-size 16
.venv/Scripts/agency.exe memory status
~~~

Backfill sends current note text to Jina, skips records already indexed for the selected model, and commits each batch separately. An edit or withdrawal during a request prevents the returned vector from overwriting a newer revision. Rerun the same command after an interruption. It reports the number of vectors updated. Each note has one vector slot. Switching provider filters out incompatible vectors. The backfill replaces older vectors in that slot and does not change the note revision. A provider failure leaves lexical recall available.

## Record a reviewed decision link

The only supported assertion in vocabulary v1 is a checkpoint that implements a decision. A trusted integration must call MemoryService.checkpoint with a passing Forge record, including the expected digests and evidence reference. This uses the existing Forge field checks. The caller remains responsible for obtaining the authentic record. Re-submit an older checkpoint through this path to register its verified revision. A manually created checkpoint note cannot qualify.

After reviewing the evidence, use the normal authenticated pilot session and CSRF header. Send POST /api/pilot/memory/records/{checkpoint_id}/implements with the current revisions and the decision ID.

~~~json
{
  "checkpoint_revision": 1,
  "decision_id": "mem_example",
  "decision_revision": 2
}
~~~

The corresponding service method is MemoryService.link_decision. It requires write access and visibility of both active records. Repeating the same assertion leaves one link. Invisible, stale or unverified endpoints return the same not-found response.

Use POST /api/pilot/memory/search or a scoped memory query with either expression below. Replace the example IDs with returned record IDs.

| Query | Result |
| --- | --- |
| implements mem_chk_example | Decisions implemented by this checkpoint |
| implemented_by mem_example | Checkpoints implementing this decision |

Lookup returns up to five direct neighbors. The relation field carries both IDs, both revisions, the predicate and the evidence reference. AMS checks both records against the current principal. A revision or withdrawal of either endpoint deletes the link. Review the evidence again before linking a changed record. To correct a mistaken assertion in this version, revise the relevant record, then restore any still-valid links.

Links are local SQLite data. Markdown export and import do not transfer them. Restore the SQLite database to preserve links. There is no automatic link inference, separate graph server, new UI, or background Forge ingestion. Use the service or the pilot API explicitly.
