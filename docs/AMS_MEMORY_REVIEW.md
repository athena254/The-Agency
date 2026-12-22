# The Agency memory review and ontology proposal

Reviewed 2026-12-21 on local main at ccbb254 with existing working tree edits. This is a design review. No runtime changes or live memory inspection. Findings use the factory backend, a temporary SQLite database and synthetic records.

## Decision

Keep AMS as the authority for content, scope, approval and revisions. Fix replacement and retrieval consistency first. Add a small versioned vocabulary and a rebuildable relationship index inside AMS if agents need to trace decisions to work and evidence. Simple keyword recall needs neither a graph database nor an ontology. A vector index can help with paraphrases but cannot establish which checkpoint implements a decision.

## Findings in priority order

Paths below are relative to src/agency/memory/service unless specified.

1. **A rejected update can withdraw the last good version.** adapter.py lines 255–277 withdraws the existing record before proposing, approving and writing metadata separately. Reusing an item ID with a body exceeding the 100,000 character limit raised invalid_body and get returned no item. This proves loss of availability, not physical erasure. For same-agent edits preserve record identity and use the expected-revision checks in service.py revise. Refactor store.py commit_revision to include the legacy metadata update in the same transaction, with any embedding computation outside the transaction. Reject implicit changes of agent. Keep Markdown publication on the existing outbox. Test invalid input, failed metadata write, concurrent edits and retry after restart. Each failure must leave one consistent current version.

2. **The same scope can produce different recall.** Butler context.py line 228 and orchestrator.py line 3438 call RetrievalEngine.semantic_search. adapter.py lines 317–355 discards native records without legacy metadata, then may scan up to 1,000 legacy items on a miss. Within the same synthetic workspace an approved native decision containing mauve returned one native hit and zero adapter hits. An adapter note containing cobalt returned one on both paths. AB-999 cobalt returned zero native hits and one adapter hit even though the ticket was absent. Preserve strict identifier matching for ticket lookups. Make mixed-query fallback explicit and label partial matches. Use one principal-bound search implementation and map authorized results into the caller's view. Define whether each caller wants legacy-only records or all authorized records before ranking. Never combine agent workspaces to improve recall. The adapter maps agents to synthetic workspaces at adapter.py lines 60–70. Real workspace access requires an explicit grant.

3. **Search silently runs out of results.** service.py lines 301–383 caps each lane at 60 before applying the cursor. With 65 approved lexical matches and a limit of 100, search returned 60 and no next cursor. Implement stable continuation within each lane, with record ID as the last tie breaker, exact matches first and duplicates excluded across pages. Alternatively expose truncation explicitly for bounded agent recall. Test 65 and 125 matches across page sizes with overlap between lanes.

4. **Review and agent context have different trust requirements.** models.py line 211 includes proposed records in scope. service.py lines 424–449 uses list_records for empty queries. A pending proposal appeared in empty-query agent_context but was absent from keyword search. No production call to that helper was established. Filter to active records before limiting agent results. Keep a separate review listing. Enforce the advertised 2,000-token budget over the actual rendered context including titles and citations. The helper currently returns a budget field. Verify with long multilingual records and pending proposals.

5. **The default semantic path is lexical.** retrieval.py lines 111–132 requires search_vectors. The factory adapter can store embeddings but lacks that method. tests/test_memory_sms_embedding.py imports item_store.MemoryStore. Add a factory-level paraphrase test using a deterministic embedder and report the retrieval mode. Measure the need for vectors before adding them. If justified, use a scoped revision-keyed index with model version and lexical fallback. Avoid paying to embed unused writes.

6. **Graph search lacks relationship semantics.** retrieval.py lines 154–190 scans up to 1,000 items and ignores the relationship argument. Both blocks and implements returned printer maintenance for cobalt deployment because both had the ops tag. This is a co-occurrence helper. The Butler and orchestrator paths above use semantic_search directly. Keep tag suggestions separate from evidence-backed relations.

## How to embed a minimal ontology

Start with one question, “Which approved decision does this Forge checkpoint implement, and what evidence supports that link?” Use existing AMS kinds for decision and checkpoint. Use stable Forge job and artifact identifiers only when a verified source supplies them. Do not infer a link from shared words.

| Subject | Predicate | Object | Required evidence |
| --- | --- | --- | --- |
| Checkpoint | implements | Decision | Explicit approved decision reference |
| Checkpoint | produced_by | Forge job | Verified checkpoint receipt |
| Decision | supersedes | Decision | Explicit replacement across distinct records |

Use ordinary revision history for edits to one record. Defer aliases and general entity tables until actual identity collisions justify them. A relationship is a claim with its own evidence, separate from a record's kind.

1. **Define the contract.** Add a small ontology.py module with versioned allowed triples and validators. For the first release support only implements between two AMS records. Store explicit reviewed assertions as structured revision data, include them in validation, idempotency hashes and round-trip serialization. Unverified extraction stays proposed. An import must resolve references within the destination scope before activation.
2. **Index on commit.** In store.py add a derived memory_relation table keyed by workspace, subject record and revision, predicate, object record and revision, evidence record and revision, and vocabulary version. Index both traversal directions. Reuse the subject as evidence when its approved revision explicitly records the link. In commit_revision update the index alongside identifiers and FTS. In withdraw remove all incident rows, including evidence references. A changed endpoint invalidates a claim until revalidated. Rebuild from authoritative approved assertions, never from tags alone.
3. **Read through MemoryService.** Add a bounded one-hop related method. Join subject, object and evidence to their current active revisions. Apply MemoryScope.sql independently to all three before counting, ranking or limiting. Recheck access at consumption. Hide unavailable links entirely. Return the predicate, supporting record ID, revision and authorized citation. Use separate resource authorization for future Forge endpoints. Never treat graph connectivity as permission.
4. **Integrate incrementally.** Start with explicit relationship questions in the principal-bound tool and Butler paths. Resolve permitted exact IDs first, then expand at most five links within the context budget. Keep ordinary search unchanged. On index failure report degraded recall and retain direct results. A feature flag can disable expansion without altering source records.
5. **Prove value.** Compare baseline and expansion on the same labeled questions covering direct identifiers, paraphrases, relationship direction, unrelated shared tags, conflicting decisions, stale revisions and revoked access. Measure correct answers with citations in the first five results, wrong links, p95 latency and context size. Require no unauthorized, withdrawn or unsupported links, no regression on exact identifiers and a measured gain on relationship questions before enabling by default. If explicit references alone answer the questions, stop there.

## Verification

The memory test selection passed 107 tests with one aiosqlite worker warning about a closed event loop. Investigate teardown separately. The synthetic probes below exercise additional cases and describe this checkout, not deployment traffic.

Run from the repository root in PowerShell with the project virtual environment.

~~~powershell
$suite = (Get-ChildItem tests/test_memory*.py).FullName
.venv/Scripts/python.exe -m pytest -q $suite tests/test_tools_memory.py tests/test_governed_memory.py tests/test_channel_memory.py --tb=short
~~~

Run the following Python with the project interpreter from the same directory. The probe uses the private adapter service only to hold workspace and database constant.

~~~python
import asyncio,tempfile,pathlib
from agency.memory.factory import build_memory_backend
from agency.memory.service.types import MemoryItem
from agency.memory.service.retrieval import RetrievalEngine
async def main():
 with tempfile.TemporaryDirectory() as d:
  async with build_memory_backend(str(pathlib.Path(d)/'ams.db')) as a:
   s=a._service
   p=a.principal_for('alpha')
   x=await a.store(MemoryItem(agent_id='alpha',content='cobalt deployment',tags=['ops']))
   await a.store(MemoryItem(agent_id='alpha',content='printer maintenance',tags=['ops']))
   e=RetrievalEngine(a)
   print('PROBE vector',hasattr(a,'search_vectors'))
   for rel in ['blocks','implements']:
    print('PROBE graph',rel,[m.content for m in await e.graph_search('cobalt',rel,agent_id='alpha')])
   r=await s.propose(p,'probe-request-001','decision','decision','mauve release',[],'workspace')
   print('PROBE before approval', [i['lifecycle'] for i in (await s.agent_context(p))['items']])
   await s.approve(p,r['record_id'],'probe-request-002',r['revision'])
   for q in ['mauve','cobalt','AB-999 cobalt']:
    print('PROBE',q,'native',len((await s.search(p,q))['items']),'adapter',len(await e.semantic_search(q,agent_id='alpha')))
   for i in range(65):
    t=await s.propose(p,f'probe-page-{i}','fact','sample','saffron',[],'workspace')
    await s.approve(p,t['record_id'],f'approve-page-{i}',t['revision'])
   page=await s.search(p,'saffron',limit=100)
   print('PROBE 65 matches',len(page['items']),page['next_cursor'])
   try: await a.store(x.model_copy(update={'content':'x'*1000000}))
   except Exception as ex: print('PROBE rejected',type(ex).__name__,str(ex)[:45])
   print('PROBE previous available',bool(await a.get(x.id)))
asyncio.run(main())
~~~
