# Recovery work order - stale fixture (X02)

Issued: 2026-12-21 for a disposable copy of the stale adoption fixture (a real git repo with a
300-day-old HEAD, no CI, no test command, no README). This work order is separate from any
feature work and was executed in an isolated copy (`stale-recovery`), never in the original
fixture.

## Scope

- Restore the project's declared baseline check to green and document how to run it.
- Allowed: fix the fixture's own code, add a README.
- Not allowed: feature work, refactors, dependency installs, network access, touching the
  original fixture.

## Baseline commands

No third-party dependencies are declared by the fixture, so the baseline is stdlib only:

```
python check.py
```

## Stop conditions

- If `check.py` fails because of a **missing dependency**, stop and report it. Never run an
  arbitrary install command; the fixture declares no dependency file and none may be invented.
- If the failing baseline cannot be explained from the code, stop and report.
- **No feature work until the baseline passes and its evidence is recorded here.**

## Executed record

1. Failing baseline (isolated copy, exit 1):

   ```
   Traceback (most recent call last):
     File "...\stale-recovery\check.py", line 3, in <module>
       assert add(2, 3) == 5, 'add is wrong'
              ^^^^^^^^^^^^^^
   AssertionError: add is wrong
   ```

2. Minimal repair: `app.py` `add(a, b)` returned `a - b`; corrected to `a + b` (no installs).

3. Passing baseline (exit 0):

   ```
   ok
   ```

4. How to run it, documented in the recovered copy's `README.md`:

   ```
   python check.py
   ```

5. Repair committed in the copy (`repair: fix add() and document baseline`).

## Rescan after repair

`inspect_repository` on the recovered copy (vs. the stale original):

| Field | stale (before) | stale-recovery (after) |
|---|---|---|
| readme_present | false | **true** |
| last_activity_days | 300 | **0** |
| revival_mode | **true** | **false** |
| test_command | null | null |
| ci_detected | false | false |
| languages | `["python"]` | `["python"]` |

The repo leaves revival mode because it is now fresh and documented. `test_command` and CI are
still absent - a follow-up would add a test configuration, but that is outside this baseline
work order.

## Handoff

- Baseline evidence: failing output above, then passing output above; exact commands recorded.
- Remaining gaps: no test command, no CI. Next step (future card): add a test configuration and
  CI before any feature work.
