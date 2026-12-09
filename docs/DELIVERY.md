# Delivery — the stats & priors exchange protocol

Scope of this document: the wire contract between a spec-editor project and
the **remote stats MCP server** — the two tools `stats_push` and
`priors_pull`, their request/response schemas, how both are versioned, and
the `local.yaml` keys that address the server. It is written down separately
from the client so the **server can be implemented independently**: a server
that satisfies what is below works with the client that ships here.

Model elements: `MOD-020` (Stats & Priors module), `COM-116` (local store),
`COM-117` (this client), `COM-118` (hierarchical priors), `ENT-011` (the
de-identified aggregate), `REQ-021` (export privacy).

<!-- @implements COM-117 -->
<!-- @implements COM-801 -->
Implementation: the delivery plugin's stats-priors client
(`StatsExchangeClient.push_stats` / `.pull_priors` / `.run`).

## 1. Configuration — `local.yaml`

```yaml
stats:
  outbound: false                             # opt-in, off by default (REQ-021)
  server_url: https://stats.example.org/mcp   # absent => local mode
  token: your-server-token                    # bearer credential, optional
  nightly_hour: 3                             # 0–23, default 3
```

* `outbound` — the privacy opt-in. While it is not literally `true`, **no
  outgoing call is made at all**, not even an empty one.
* `server_url` — the remote MCP endpoint. Absent, blank or unusable means
  **local mode**: the client makes no connection, reports `local_only`, and
  does not retry. The local store (`delivery/stats/tasks-YYYY-MM.jsonl`) and
  the local prior estimator keep working unchanged.
* `token` — passed by the transport as the server's credential. It never
  appears in a payload.
* `nightly_hour` — when the nightly exchange window opens, in the local time
  of the clock the client is given. One exchange per window; a manual run is
  always allowed and ignores the window. A missing, non-integer or
  out-of-range value falls back to `3`.

A missing `local.yaml`, a missing `stats` section or an unusable value reads
as "not configured" — the offline default, never an error. All four keys live
only in `local.yaml` (which is not committed); nothing about the server is
stored in the project's model or journal.

## 2. Versioning

| Version | Where | Meaning |
| --- | --- | --- |
| `protocol_version` | every request and `priors_pull`'s response | This document's contract. Current value **1**; a client rejects a response announcing any other value. |
| `schema_version` | every `StatsAggregate` record | ENT-011's record schema. Current value **1**. |
| `version` (priors set) | `priors_pull` response | The server's opaque id for one priors set. A bounded token: `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`. |

A server may not add fields to a response: the client validates a priors set
with a closed schema, and an unknown field makes the set *incompatible*
(§4.3), not partially usable. Extending the protocol therefore means
bumping `protocol_version`.

## 3. `stats_push` — the project reports its aggregates

Request:

```json
{
  "protocol_version": 1,
  "schema_version": 1,
  "source_id": "9f2c1ab4d5e6f708",
  "records": [
    {
      "record_id": "a1b2c3d4",
      "schema_version": 1,
      "timestamp": "2026-09-25T10:00:00Z",
      "class_key": "coding-small-domain-backend",
      "arm": {
        "model": "alpha",
        "provider": "anthropic",
        "model_version": "v1",
        "harness": "55aa01bc"
      },
      "outcome": "success",
      "cost": 1.25,
      "moves": 3,
      "attribution": "coder/code_defect",
      "verification_strength": 0.75,
      "source_id": "9f2c1ab4d5e6f708"
    }
  ]
}
```

* `records` is exactly ENT-011's closed field set — eleven top-level fields,
  four `arm` fields, every string a bounded code-like token, `timestamp`
  truncated to the hour. **No** goals, paths, element ids, element text,
  module names, URLs or content hashes ever appear; the payload is built by
  `src/stats_priors/outbound.py`, which strips anything else before it
  validates (REQ-021).
* `source_id` is an anonymous digest of the project path — the unit the
  server caps a single source's weight at (COM-118), never a name or a path.
* `outcome` ∈ `success | fail | abandoned`; `verification_strength` ∈
  `[0.0, 1.0]`.

Response:

```json
{ "accepted_record_ids": ["a1b2c3d4"] }
```

* **Idempotency is by `record_id`.** The server must treat a `record_id` it
  already holds as a duplicate and keep its first copy.
* The client pushes only records the server has not acknowledged yet, and
  records the acknowledgement in `delivery/stats/pushed_records.json`.
* A response naming no accepted ids acknowledges nothing: those records are
  offered again in the next window, which the rule above makes harmless. A
  server that accepts everything should echo every id it was given.
* Any other shape, a transport error, a timeout or an HTTP failure ends the
  push as `failed`. It is **not retried** in that run, nothing is
  acknowledged, and the project carries on with local data.

### 3.1 Transport and timeouts

<!-- @implements COM-801 -->
Both tools are called by the streamable-HTTP transport (COM-801,
`stats_priors/transport.py`, `StreamableHttpTransport`) as one MCP
`tools/call` JSON-RPC request, `POST`ed to `stats.server_url`:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": { "name": "stats_push", "arguments": { "protocol_version": 1, "...": "..." } }
}
```

* Headers: `Accept: application/json, text/event-stream`, and
  `Authorization: Bearer <stats.token>` when a token is configured.
* `arguments` is exactly the request body of §3 / §4.1 — the transport neither
  builds nor adds to it.
* The server may answer with a plain JSON body or an SSE stream; with SSE the
  last `data:` event is the JSON-RPC response.
* The tool's answer (the response body of §3 / §4.2) is read from
  `result.structuredContent`, or, failing that, parsed from the JSON text in
  `result.content[0].text`.
* Timeouts: **5 s** to connect, **30 s** for the response.
* One attempt per call, no retries. A timeout, network error, HTTP error status,
  JSON-RPC `error`, `result.isError: true` or malformed result is returned
  to the client as `{"error": "<reason>"}`, never raised. The reason never
  contains the token, and the token is never logged.

## 4. `priors_pull` — the project fetches a priors set

### 4.1 Request

```json
{ "protocol_version": 1, "current_version": "2026-09-20.3" }
```

`current_version` is the priors-set version in force locally, or `null` when
the project has never applied one. A server may use it to answer "nothing
new" by returning that same version.

### 4.2 Response

```json
{
  "protocol_version": 1,
  "version": "2026-09-27.1",
  "priors": [
    {
      "class_key": "coding-small-domain-backend",
      "arm": {
        "model": "alpha",
        "provider": "anthropic",
        "model_version": "v1",
        "harness": "55aa01bc"
      },
      "success_rate": 0.72,
      "cost": 1.4,
      "observation_weight": 18.0
    }
  ]
}
```

* `success_rate` ∈ `[0.0, 1.0]`; `cost` and `observation_weight` ≥ 0.
* The set is written to `delivery/stats/priors-<version>.json` and becomes
  the current version; the version it replaced stays recorded as the
  previous one (COM-116, `delivery/stats/priors_version.json`), which is what
  makes a rollback a lookup rather than a recomputation.
* On success the client returns a `routing/priors_updated` journal record
  carrying `priors_version`, `previous_version`, the number of pairs and
  `reason: priors_pull`. The caller writes it; the client never writes the
  journal itself.
* A response whose `version` equals `current_version` is `nothing_to_do`:
  nothing is written and no event is published.

### 4.3 An invalid or incompatible set

A response is refused when it announces an unsupported `protocol_version`,
carries an unknown field, states a malformed `version`, or fails validation
of any prior in it (out-of-range `success_rate`, negative cost, missing arm
field). Then:

1. the set is **not** applied and **not** written;
2. the priors version in force is **rolled back** to the previous one;
3. a `routing/priors_updated` record is returned with
   `reason: rejected_priors_set` and the detail of why;
4. no exception reaches the caller.

The same holds for a failed call (`failed`), except that nothing is rolled
back: the version already in force stays in force.

## 5. Scheduling

`StatsExchangeClient.run(transport, now=..., manual=False)`:

* runs when the nightly window (`nightly_hour`) has come round and nothing
  ran in it yet — one exchange per window, tracked in
  `delivery/stats/exchange_state.json`;
* runs unconditionally with `manual=True`;
* otherwise returns `ran=False` and touches neither the transport nor the
  state file;
* pushes before it pulls, so the priors that come back already account for
  what this project just reported.

<!-- @implements COM-117 -->
It returns an `ExchangeRun`. The caller journals it; the client writes no
journal entries itself.

| Field | Meaning |
| --- | --- |
| `ran` | Whether an exchange happened at all. |
| `reason` | `manual run`, `nightly window` or `not due in this nightly window`. |
| `push.status` | How `stats_push` ended (statuses below). |
| `push.sent_record_ids` | The records offered to the server (what was pushed). |
| `push.acknowledged_record_ids` | The records the server confirmed. |
| `pull.status` | How `priors_pull` ended. |
| `pull.version` / `pull.previous_version` | The priors version now in force and the one before it. |
| `pull.rolled_back_to` | Set when an incompatible set was refused (§4.3). |
| `push.detail` / `pull.detail` | Why it failed or was refused. |
| `records` | The `routing/priors_updated` record to journal, if any. |

Statuses (`ExchangeStatus`): `ok`, `nothing_to_do`, `local_only` (no server
or not opted in), `failed` (the one attempt failed) and `invalid` (the priors
set was refused and rolled back).

## 6. Offline-first, in one list

| Situation | What happens |
| --- | --- |
| `stats.outbound` not `true` | No call at all. Status `local_only`. |
| No `stats.server_url` | No call, no connection, no retry. Status `local_only`. |
| Server unreachable / erroring / answering nonsense | One attempt, no retry, no exception. Status `failed`; local aggregates and local priors stay in use. |
| Priors set invalid or incompatible | Previous version restored; `routing/priors_updated` explains it. Status `invalid`. |
| Nothing new to push | No call. Status `nothing_to_do`. |

None of these is an error of the main flow, and none of them degrades it:
without a server the module is fully functional on local data (MOD-020).

<!-- @implements REQ-008 -->
## 7. For analysts: the `RequirementChange` contract

Scope of this section: the schema an analyst (human or LLM) fills in to
create or edit requirements through `analysis/skill.py`
(`RequirementChange` / `RelationshipChange`, applied by
`analysis/apply.py`). It is unrelated to the stats/priors protocol above;
it is documented here because both are delivery-facing contracts of the
Feedback Loop Plugin (COM-047, COM-048, COM-049, COM-050).

### 7.1 Fields

| Field | Required? | Meaning |
| --- | --- | --- |
| `id` | optional | Existing requirement id to edit. Omitted = create a new element. |
| `aspect` | **required** | The model aspect the element belongs to. |
| `element_type` | **required** | The element type within that aspect. |
| `title` | **required** | ≤150 chars. |
| `content` | **required** | ≤4000 chars — the required behaviour. |
| `observation` | optional | ≤800 chars — what was actually observed (narrative of what happened), kept separate from `content`. |
| `parent` | optional | Re-parents the element (an edit) or sets its parent (a create). |
| `reason` | **required** | Why this change is made. For a create, must also name the search that proved no suitable existing element exists. For `status="deprecated"`, must say why the element is no longer needed. |
| `acceptance_mode` | optional, default `"append"` | `"append"` adds `acceptance[]` entries targeting this element to its existing list; `"replace"` makes them the element's whole list, retiring any criterion not re-stated. |
| `status` | optional | `"reviewed"` or `"deprecated"` only — no other value, including `"draft"`/`"confirmed"`, is accepted. Omitted = leave status alone. |
| `relationships` | optional, default `[]` | List of `{type, target, role?}` this change adds from this element to another. |

The schema is closed (`extra="forbid"`): any field not in this table is
rejected outright, not silently ignored.

### 7.2 Deprecating an element — and what happens to its children

The **only** way to deprecate a requirement is:

```yaml
id: HLS-001
status: deprecated
reason: "non-empty explanation of why HLS-001 is no longer needed"
```

* `status: deprecated` is allowed **only** when `id` is given (an existing
  element) — a requirement cannot be created already deprecated.
* `reason` **must** be non-empty; it is recorded on the element's change
  journal alongside the status change.
* **Children**: an active child of a requirement being deprecated must be
  addressed in the same change set — either:
  * given its own `status: deprecated` entry, or
  * re-parented elsewhere via `parent` on its own entry.
* Setting `cascade: true` on the deprecated element's own entry deprecates
  every active descendant this change set does not otherwise address,
  automatically, with a reason derived from the parent's. `cascade` is only
  meaningful together with `status: deprecated`; setting it without that is
  rejected.

### 7.3 Relationships

`relationships` is how a change links its element to another one using the
project methodology's own relationship types (e.g. `realized_by`,
`implements`, `uses`) instead of prose:

```yaml
relationships:
  - type: realized_by
    target: SCR-018
```

* `type` must be one of the relationship types the **methodology allows for
  this change's own `aspect`** — a type valid for a different aspect is
  rejected.
* `target` may be an existing element id, another id this same document
  edits, or the 0-based index of another entry in the same
  `requirement_changes` list.
* `role` is optional, free text.

### 7.4 What is *not* a way to change status

Two patterns look like they change an element's lifecycle but do **not**:

* Writing the word **"DEPRECATED"** into `title` or `content`. This is text,
  not state — it does not remove the element from active use, does not
  cascade to children, and is not picked up by traceability or validation.
  Use `status: deprecated` (§7.2) instead.
* Manually walking an element through **`confirmed` → `draft` →
  `reviewed`** to "reset" it. A `confirmed` element is demoted to `draft`
  automatically, and *only*, when an edit actually changes its `content`,
  `observation` or effective `acceptance` criteria (COM-050) — never by an
  analyst asserting a status transition outside of the `status` field.
  `title`/`parent`/`relationships`-only edits never move a `confirmed`
  element off `confirmed`.

## Operator notes: run against the owner build (COM-1573)

The old-to-new role queue migration (REQ-167 alias pairs, e.g. `project-manager` -> `delivery-coordinator`) runs in exactly one place: the control server of the build that owns the new names, once at its start-up. It journals `queue/role-streams-migrated` and, with that marker present, does nothing.

- Run operator scripts and CLI commands against a queue only with the build that owns it. A process on an older build, or one that declared no loop (CLI command, test, one-shot script), connects **read-only**: it never migrates, moves or deletes streams, groups or claim marks.
- If a queue is owned by another build, do not "fix" it from a script; start that build's control server and let it migrate.
- A missing consumer group is recreated (`queue/group-recovered`), never read as an empty queue; a re-delivered acked record is dropped with `queue/replay-dropped`.
