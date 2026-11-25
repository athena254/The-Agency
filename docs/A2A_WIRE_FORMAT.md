# A2A wire format (typed envelope + canonical codec)

A2A moves a typed message from one registered Agency agent to another. This
document describes **only the envelope/codec** (`agency.a2a.envelope`); the
loopback-only, bearer-token-gated transport and the delegation into the kernel
task lifecycle are separate surfaces. No socket is opened by this module.

## Envelope

One JSON object per frame. The shape is **closed**: exactly these seven keys,
no unknown, missing, or duplicate keys.

| Field | Type | Meaning |
| --- | --- | --- |
| `proto` | string | Protocol version, always `"agency-a2a/1"`. |
| `id` | string | Sender-chosen message id (1–128 chars). |
| `kind` | string | Closed set: `task-request`, `task-status`, `task-result`, `task-cancel`, `error`. |
| `sender` | string | Registered sending agent id (1–128 chars). |
| `recipient` | string | Registered receiving agent id (1–128 chars). |
| `payload` | object | Closed, kind-specific body (below). |
| `digest` | string | Lowercase 64-hex SHA-256 of the canonical body. |

Payload schemas (all require `task_id`, 1–128 chars):

| Kind | Other fields |
| --- | --- |
| `task-request` | `title` (0–256 chars), `input` (object) |
| `task-status` | `status` (one of `pending`, `running`, `completed`, `failed`, `blocked` from `TaskStatus`) |
| `task-result` | `output` (object) |
| `task-cancel` | `reason` (1–512 chars) |
| `error` | `code` (1–64 chars), `message` (1–1024 chars) |

`TaskStatus` is imported from `agency.kernel.tasks`; the envelope reuses the
existing task lifecycle values rather than defining a second status set.

## Canonical bytes and digest

`canonical_json` is re-exported unchanged from `agency.peer_envelope`: UTF-8,
NFC-normalized strings, object keys sorted by UTF-8 byte order, no whitespace,
integers only (floats rejected), bounded nesting, duplicate keys rejected.

- `body` = every envelope field except `digest`.
- `digest` = `SHA256(canonical_json(body))`, lowercase hex.
- `encode` emits `canonical_json({**body, "digest": digest})`.
- `decode` re-encodes the parsed object and requires **exact byte equality**
  with the input; any whitespace, reordered keys, duplicate key, float, or
  non-NFC string is rejected before any field is read.

Two messages with the same fields serialize to identical bytes regardless of
mapping insertion order, and re-encoding decoded bytes reproduces them
byte-for-byte. Changing `id`, `kind`, `sender`, `recipient`, `payload`, or
`digest` without recomputing the digest is rejected.

## Validation order and failure mode

Decode: wire type/size bound (64 KiB) → strict UTF-8 JSON parse → canonical
byte-equality check → closed envelope field set → digest shape → closed body
field set → `proto`/`kind`/id/sender/recipient shape → closed payload schema and
field types → digest recomputation. Any failure raises `A2AError` and produces
no partially accepted message. Unknown kinds and unknown fields are rejected,
never ignored.

## Authority bounds

`digest` is **tamper-evidence, not a signature**: it detects changes to the
bytes but does not authenticate the sender. Authenticity is supplied by the
loopback bearer-token transport (a separate surface), which must refuse any
non-loopback bind. Decoding a message does **not** create, mutate, complete, or
authorize a task; delegation still goes through `TaskManager`, audit, and
policy. No peer execution grant, quorum rule, or actuation authority is
created here. The specs mark fault bound, validator set, quorum, membership
change, expiry/skew, and human-input proof UNDECIDED; this codec encodes none
of them and fails closed on anything it does not recognize.
