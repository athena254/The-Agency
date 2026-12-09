# Live feature tests — 2026-12-09T21:57:07.536331+00:00

- Mutating: **False** · Total: 2 · Wall: 16 ms
- Counts: {'PASS': 2}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner'}

## Slowest

- LT-31: 3 ms (PASS)
- LT-32: 2 ms (PASS)

## Failures / errors

- none
## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-31 | Security guards (pilot) | NEG | PASS | 3 | Pilot malformed JSON write rejected |
| LT-32 | Security guards (pilot) | NEG | PASS | 2 | Pilot oversized body rejected (32KiB cap) |
