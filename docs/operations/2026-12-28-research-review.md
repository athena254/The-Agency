# Workspace research and review

## Trial results

The [live receipts](2026-12-28-research-review.json) use temporary workspace
identities and the configured free DeepSeek model. They are follow-ups to
the [original scorecard](2026-12-28-workspace-trials.md). The 28/42 baseline
has not been rescored.

- R02 passed with a server-selected Nobel Prize page. The fetch returned
  HTTP 200 and the model selected a matching passage. A second live run used a
  public query limited to the official site, fetched three search results and
  passed the same case. Neither trial covers the other nine research cases.
- In the first memo trial a throttled call and an unresponsive reviewer
  left the request blocked. A new trial reused the saved owner decisions,
  two specialist findings and the original memo. The reviewer requested
  removal of a promise about the next bake. The writer corrected the line,
  a separate review call approved the new memo and replay made no further
  calls. All three live stages recovered from throttling. The approved
  answer still includes a speculative caveat about damaged stock.

## Enable source-backed factual answers

In a workspace with an authorization callback, grant a ResearchPlan on the
single-agent executor returned for an eligible request. Use an existing
ToolRegistry with the authorized web_search and web_fetch tools. Reuse
the same registry on every resolution. The server chooses the public
query or up to three reference URLs. Never forward a private board thread,
raw user message or model-generated query to search automatically.

```python
from agency.work_dispatch import Executor
from agency.work_research import ResearchPlan

plan = ResearchPlan(
    registry,
    urls=("https://www.nobelprize.org/prizes/physics/1921/summary/",),
)
# For a search instead, use ResearchPlan(registry, query=approved_public_query).
executor = Executor(agent_id, model, pool, reservation, research=plan)
```

The model selects one short, contiguous quote from a numbered document.
The dispatcher checks the exact words after whitespace normalization. It
returns the final fetched HTTPS URL, quotation and SHA-256 digest of the
normalized text used for matching. Search snippets are never evidence.
Verification establishes provenance only. It cannot detect a misleading
excerpt or determine whether the publication itself is correct. This mode
is for short factual answers. Multi-source reports and automatic verification
of every assertion in arbitrary team documents remain open.

## Request a revision

For a page or synthesis, the reviewer returns one of three responses.

- `APPROVE` releases only the reviewed version.
- `REVISE: <defect and specific fix>` supplies up to 400 characters on one line.
  If the writer and reviewer both have zero cost reservations, one new
  writer assignment and one new review are allowed. The original assignments
  stay in the private queue history. Existing provider and layout retries
  remain bounded per assignment. The revised page must pass configured
  browser checks before review.
- `REJECT` is terminal. Malformed decisions also block delivery.

A second revision request or a paid revision leaves the work blocked.
The authenticated status response includes redacted review_feedback when
available. Only the private writer receives the rejected draft for revision.
No revision can approve itself. Replaying the original request does not
start another cycle.
