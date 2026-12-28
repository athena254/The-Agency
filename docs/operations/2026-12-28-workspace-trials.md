# Butler workspace trials, 28 December 2026

A temporary human workspace used the in-process Butler HTTP app with matching
bearer and session identities. The free OpenCode probe returned 429. The live
calls used the configured free DeepSeek model through TokenRouter. Roles had
separate calls to the same model. No production grants were created.

## Non-coding baseline

The trial sent both scorecard files through the optional workspace branch of
`POST /v1/message` and read the private status links. It used the repository
scorer with a text-only executor. The [receipts](2026-12-28-workspace-trials.json)
contain first-attempt outcomes, including retries. This is a separate baseline
from the standard `/v1/tasks` run with research and calculation tools.

| Category | Passed | Cases | Median provider seconds |
|---|---:|---:|---:|
| Research | 0 | 10 | 5.16 |
| Maths | 9 | 10 | 5.58 |
| Data | 10 | 10 | 6.33 |
| Hard | 9 | 12 | 7.68 |

**28 of 42 passed.** Times sum measured HTTP responses per case, including
throttles but excluding queue waits, backoff and missing timings. Cost
reservation was zero. No provider invoice was inspected. Token counts cover
reported responses only.

- R02 and R06 exhausted throttled attempts. The other eight answers contained
  the expected fact and a named source. None supplied the required URL. No
  source was independently checked in this run.
- M07 and H01 failed without a usable answer. H09 selected Alan instead of
  Radia. H08 mistakenly read “in order” as a board query. After the routing
  fix the model replied 11 instead of 13. The original grade stands.
- The descriptive statistics shortcut landed after the baseline. Its separate
  HTTP test verifies that the median request makes zero model calls.

## Website

The first team run obtained three admission votes and six findings. The
writer failed. A subsequent attempt returned HTTP 524, then a stream returned
empty content. With streaming, thinking disabled and a larger output budget,
a fresh writer and reviewer used the saved findings in a new temporary
workspace. The reviewed [original](../examples/daybreak-team/original.html)
passed at 390 and 1440 pixels. Replay made zero new calls. Manual review
found a caption overlap and 6 pixels of overflow at 320. The [edited copy](../examples/daybreak-team/index.html)
removes the caption and adjusts heading, figure and header spacing. The
browser gate now includes 320, 390, 768, 1280 and 1440 pixels.

## Operations and marketing

The shift memo used 96 available croissants, 84 preorders and a four-unit
replacement reserve. Initial owners declined or added extra prose. Explicit
specialties and a single-word vote resolved those issues. A later reviewer
rejected drafts, including the final revision based on saved findings and
editor feedback. Its one-word decision gave no reason. The private queue
blocked delivery and replay made zero extra calls. The arithmetic was
correct. The final draft included an unnecessary limitation about stock
condition. A useful next step is private, specific feedback on rejection.

### Separately edited reference memo

The shift sheet lists 96 croissants and 84 preorders. Keep four aside for
replacements as requested by the manager. That leaves **8 for walk-ins**
(96 − 84 − 4). After the eighth sale, mark croissants sold out and keep
preorders and replacements separate.

Tell customers “We've sold out of croissants for walk-ins today.”
