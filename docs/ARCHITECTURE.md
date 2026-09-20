# Architecture

Spec Editor turns requirements documents into structured specifications
using multiple AI agents in debate.

## Pipeline

```
sources_raw/*    →  [ingestion]  →  source/*.md   →  [spec-editor run]  →  aspects/*.md
(PDF, chat logs)     (auto)          (cleaned)          (agents debate)      (structured spec)
```

Ingestion runs automatically on `spec-editor run`:
1. Scans `sources_raw/` for new files (PDF, TXT, Telegram messages)
2. Classifies requirement vs spam (LLM batch)
3. Extracts structured facts → `source/filtered_*.md`
4. Creates SRC elements in `aspects/sources/` for traceability

## Components

### Agent Dialogue

Two agents + orchestrator work in structured rounds:

- **Agent 1 & Agent 2** — work on all methodology aspects collaboratively
- **Orchestrator** — monitors dialogue, resolves conflicts, decides completion

Agents can spawn **skill-based helpers** for specialised tasks:
`scenario_decomposer`, `ui_navigator`, `metrics_linker`, `traceability_checker`.
Each skill has a focused prompt and toolset defined in `skills.yaml`.

Agents use **blind voting** (4 strategies: consensus, majority, weighted, debate)
to resolve disagreements without anchoring bias.

### Language Support

Prompts auto-detect source document language (Cyrillic → Russian, etc.)
and switch to the appropriate language pack. Available languages:
EN, RU, ES, FR, DE. Customise via `SPEC_EDITOR__PROMPT_LANGUAGE` env var.

### Storage

Elements are stored as Markdown files with YAML frontmatter:

```markdown
---
id: MOD-001
aspect: modules
element_type: module
title: Authentication Service
status: draft
derived_from: [SRC-001]
relationships:
  depends_on: [{role: relates_to, target: MOD-007}]
---
Central authentication service handling user login, registration,
and session management with OAuth2/OIDC support...
```

Git-native: diff, merge, blame, history.

**Attributes.** Type-specific values (e.g. a `module`'s `technology`/
`responsibility`, a `scenario`'s `actor`/`goal`) are stored as flat, top-level frontmatter
keys — never as a nested `attributes:` block — under `Element.attributes` in
memory. Which keys are valid for which `(aspect, element_type)` is declared per
methodology (`methodology.yaml`), not hardcoded in the model. On read, the
parser classifies each unrecognised frontmatter key using that methodology
schema: a declared attribute name becomes an `attributes` entry, a declared
relationship type name becomes a relationship, and anything else falls back to
the legacy shorthand rule (string / list-of-string → relationship, everything
else → attribute) so older files without a methodology never fail to parse.
`write_element`'s `attributes` parameter is validated against the methodology
and coerced to the declared type; `run_validate` reports undeclared attributes
or type mismatches as warnings (`attribute_undeclared`, `attribute_type`), not
errors — invalid or unknown attributes are stored losslessly rather than
rejected.

**External channel sync (inbound).** `spec-editor analyze --channel
<type[:name]>` (`src/cli/commands_ingest.py`) pulls one configured `chat`/
`tracker` channel (`local.yaml: channels:`) on demand, mirrors its items into
`sources_raw/` in the same Markdown shape
`src.ingestion.telegram_hook.MessageProcessor` writes, and feeds them into the
same file/text analysis path as `--file`/`--text` — so channel messages flow
through the normal ingestion pipeline above. A plugin can extend this with
outbound sync and additional channel kinds — see the "Plugins" section
below.

### Diff & Element Versions

Every element write is content-addressed (`src/storage/blobs.py::BlobStore`):
the full text of each version is written once, write-once and atomically,
to `journal/blobs/<sha256[:2]>/<sha256>.md`, keyed by its own sha256 —
identical text (even across different elements) dedupes to one blob. The
blob is written *before* `FilesystemStorage`'s `os.replace` on the element
file, so a crash mid-write never leaves a journal event pointing at a
version that was never stored. Disabled together with the journal
(`SPEC_EDITOR_JOURNAL=0`).

`element/changed` events carry `before_hash`/`after_hash`/`path` (created:
`before_hash=null`; deleted: `after_hash=null`; a merged write carries
both) — optional fields, so older events on disk without them still read
back fine. The `element_versions` projection
(`src/journal/projections/element_versions.py`) folds these into, per
element, a version list (`{seq, ts, run_id, agent, action, before_hash,
after_hash}`) and a `current_hash`; a version whose event predates these
fields folds in as `unknown` rather than erroring.

`src/diff/` computes two things from a pair of stored versions, using the
same methodology-aware parser (`ParseSchema`) the storage layer itself
uses: an `ElementDelta` (`fields_changed`/`attributes_changed` as `{before,
after}` pairs, `relationships_added`/`relationships_removed`, and a
`content_diff` — a unified diff of the body only) per element, folded into
a `ChangeSet` (`scope`, `deltas`, `stats`) over one of several scopes:
`element` (an element's full history), `run` (one run's touched elements),
`run_tree` (a run plus its delegated descendants), `change` (an `IMP`:
itself + elements touched by runs carrying its `change_id` + elements
`derived_from`/`resolves`/`tested_by` it), and `window` (`since_ts`/
`until_ts`, optionally `agent`); a plugin can register further scope
kinds. Within a scope, an
element that changed more than once collapses to one delta (first `before`,
last `after`).

Read-only MCP tools (`src/mcp/diff_tools.py`): `changeset_get(scope_kind,
scope_id?, since_ts?, until_ts?, agent?, include_content=false)`,
`element_at(element_id, hash)` (a parsed element plus its raw text for one
stored version), `element_versions(element_id)`. CLI: `spec-editor diff
--run/--change/--element/--since [--agent] [--json]`
(`src/cli/commands_diff.py`).

The frontend renders all of this through one shared `DiffPanel`
(`packages/frontend/src/components/diff/`, pure `diff/{types,model}.ts`
helpers) wired into Runs (a run's own result) and Trace map (a "changes"
overlay). In VS Code, a `spec-editor-blob:` `TextDocumentContentProvider`
(`packages/vscode-extension/src/blobDocuments.ts`) resolves one stored
version via `element_at`, and the "Show changes"/"Show History" commands
open a native `vscode.diff` between two such URIs.

A plugin can extend the same `ChangeSet`/`DiffPanel` machinery with its
own scope kinds and element types — see the "Plugins" section below.

### Code Traceability

Annotate your source code with `@implements`:

```python
# @implements("MOD-001")
class AuthService:
    def login(self, email, password): ...
```

Supported languages: Python, TypeScript, JavaScript, Go, Java, Kotlin, Rust.

### MCP Server

40+ tools exposed via Model Context Protocol. External AI agents (Claude Code, Zed, Cursor)
can read your specification:

```bash
spec-editor mcp
```

Key tools: `search_elements`, `read_element`, `list_all_elements`,
`run_validate`, `run_metrics`, `find_related`, `get_file_tree`.

### Methodologies

Specifications follow a YAML-defined methodology — a structure of aspects,
element types, and relationships. Built-in:

| Methodology | Description |
|-------------|-------------|
| `waterfall` | Full spec: 8 aspects (sources, modules, scenarios, UI, entities, NFR, implementation, metrics) |
| `waterfall-ru` | Russian-localised waterfall methodology |
| `agile` | Sprint backlog: epics → user stories → acceptance criteria |
| `scrum` | Agile + sprints (goal, capacity, velocity, DoD) |
| `kanban` | Agile + workflow stages (WIP limits, cycle time) |
| `api-first` | OpenAPI 3.0 contracts |

Create custom methodologies in YAML — see `methodologies/waterfall.yaml` for the format.

### Export Formats

```bash
spec-editor export -p .              # SRS document (Markdown)
spec-editor export -p . -f trlc      # TRLC (BMW-compatible)
spec-editor export -p . -f openapi   # OpenAPI 3.0
spec-editor export -p . -f jira      # Jira CSV import
```

## Pluggable Subsystem Architecture

All infrastructure subsystems follow the same pattern: **ABC → factory → `local.yaml` config**.
This allows swapping backends without changing agent code.

```
local.yaml          src/<subsystem>/__init__.py     Implementation
──────────          ──────────────────────────     ──────────────
secrets:            SecretProvider ABC              env, aws_secrets, vault, noop
events:             AbstractEventBus ABC            redis, memory, nats
notifications:      Notifier ABC                    log, slack, telegram, email
auth:               AuthProvider ABC                noop, casbin, openfga
memory:             MemoryProvider ABC              file, none
```

Each subsystem has a factory function (`create_*`) that reads `local.yaml`,
dispatches on `backend:` key, and falls back to a sensible local-first default.
A plugin can register further subsystems this way — e.g. the Pro plugin adds
`templates:`/`enforcement:` for its architectural code-generation feature.

### Plugins (`src/hooks.py`, `plugins/`)

The OSS core works only with the requirements model; anything beyond that
belongs to a plugin (today: a private Pro plugin, gitignored).
Plugins extend the core through `SpecEditorPlugin` — MCP tools/schemas, CLI
commands, agent roles, an `on_run` hook, HTTP routes, journal projections
and event kinds, background services, `spec_editor_system` subcommands, a
`capabilities()`/`GET /capabilities` descriptor, and a frontend manifest +
static bundle. See `docs/PLUGINS.md` for the full contract.

### Secrets Provider (`src/secrets/`)

Resolves API keys, passwords, and tokens. Backends: `env`, `aws_secrets`, `vault`, `noop`.

```yaml
secrets:
  backend: env
```

### Event Bus (`src/events/`)

Inter-component pub/sub messaging. Backends: `redis`, `memory`, `nats`.
Used by storage layer to publish `elements:changed` events.

### Notifier (`src/notifiers/`)

Sends alerts on lifecycle events. Backends: `log` (stderr), `slack`, `telegram`, `email`.

### Auth Provider (`src/auth/`)

Access control for multi-user/enterprise. Backends: `noop` (allow all), `casbin` (RBAC), `openfga` (ReBAC).

### Memory Provider (`src/memory/`)

Layered agent memory, modeled on Hermes Agent's `MemoryProvider`. Each
agent's system prompt is assembled by `MemoryManager.assemble()` from
fixed, ordered layers; a character limit per layer is the curation
mechanism — the writer must trim or replace an existing entry to make
room rather than growing the layer without bound.

| Layer | Carrier | Limit | Writer |
| --- | --- | --- | --- |
| persona | the agent's existing skill/role prompt | — | human |
| customer / product (shared) | `<project>/memory/CUSTOMER.md` | 1500 chars | any agent with policy `customer: write` |
| personal long-term | `<project>/memory/agents/<agent_key>/MEMORY.md` | 2200 chars | the agent itself |
| episodic | FTS5 (or LIKE-scan fallback) over the journal, `<project>/journal/fts.sqlite` | on demand | automatic |
| task context | the caller-supplied brief/elements for the current task | per task | caller |

`persona + customer + personal` is the *stable prefix*: each provider
freezes its customer/personal snapshot once, in `initialize()`, and does
not re-read it for the rest of the session — this keeps that prefix
byte-for-byte stable across LLM calls so provider-side prompt caching
stays effective. `episodic`/`task` are recomputed every turn. Writes
(via the agent-facing `memory` tool: `{action: add|replace|remove,
target: customer|personal, content?, old?}`) still land on disk
atomically and immediately; they simply take effect starting the next
session, not the current one.

Per-agent access is governed by `agents.yaml`'s `memory:` policy
(`src/agents/registry.py::MemoryPolicy`: `personal: bool`,
`customer: "none"|"read"|"write"`, `episodic: bool`) — see
`data/agents.example.yaml`. Every layer assembly and every memory write
is journaled (`prompt/assembled`, `memory/write`) as sizes/hashes only,
never the underlying text (enforced by `src/journal/models.py`'s privacy
guard for `prompt/assembled`; `memory/write` follows the same
never-the-text convention by construction).

```yaml
memory:
  backend: file        # file (default) | none
  customer_limit: 1500
  personal_limit: 2200
  episodic: true
```

Disable memory entirely for a project with `memory: {backend: none}`,
or globally with the `SPEC_EDITOR_MEMORY=0` environment variable — both
make `create_memory_manager()` return `None`, and every integration
point (`BaseAgent`, `Agent`) falls back to its pre-memory behavior
exactly.

### LLM Profiles (`src/providers/`)

An `llm_profile:` in `agents.yaml` (see `data/agents.example.yaml`) names an
ordered fallback `chain` of `{provider, model}` routes plus a per-profile
`suspension` (circuit-breaker) policy, modeled on Rivet 2's LLM Profile
Suspension. `create_provider_for_agent`/`create_provider_for_role`
(`src/providers/__init__.py`) build a `ProfileProvider`
(`src/providers/profiles.py`) that tries each route in order and tracks
per-route health in `LLMHealthStore` (`src/providers/health.py`, SQLite at
`<project>/.spec-editor/llm_health.sqlite`).

| `SuspensionPolicy` field | Meaning |
| --- | --- |
| `enabled` | Turns suspension on/off for the whole profile. When `false`, every route is always eligible — no route is ever suspended. Use this on a profile's final fallback route so there's always something to try. |
| `failures` | Number of failed results within `window_s` that suspends **that route** (other routes in the chain are unaffected). |
| `window_s` | Rolling window (seconds) over which failures are counted. |
| `suspend_s` | How long (seconds) a suspended route stays suspended before a recovery attempt is admitted. |
| `first_output_s` | Deadline (seconds) for a single route call (`asyncio.wait_for`); exceeding it abandons the call, counts as one failure, and moves to the next route immediately. |

Once a route's suspension elapses, exactly **one recovery attempt** is
admitted: success resumes it (failure window cleared), failure re-suspends
it immediately (bypassing the normal `failures` threshold). If every route
in the chain is currently suspended, `complete()` raises
`AllRoutesSuspended` rather than trying a suspended route as a last
resort — a profile that needs an always-available fallback should set
`suspension.enabled: false` on itself instead.

Configuration/validation errors (HTTP 400/401/403/404/422, detected via
`NonRetryableProviderError` or the `is_non_retryable()` heuristic) and
`asyncio.CancelledError` never count toward a route's suspension. Every
decision (used / skipped-as-suspended / failed / timed out / recovery
attempted / resumed / suspended / all-suspended) is journaled as an
`llm/profile-decision` event — metrics and route ids only, never prompt or
response text.

### Roles (`src/agents/registry.py`)

`Methodology.roles` (`name`/`title`/`description`/`skills`/`aspects`/
`llm_profile?`/`analysis`) lets a methodology declare the analysis-agent
roles it expects, alongside a `domain:`/`tags:` header used to pick a
methodology for a project (`data/methodologies/waterfall*.yaml`).
`AgentRegistry` unions role sources with later sources overriding a
same-named role: methodology `roles:` → `agents.yaml: roles:`.
`AgentRegistry.instantiate_role(role, key?, overrides?)` composes a fresh
`AgentSpec` from a role template. `spec-editor init` writes a v2
`agents.yaml` instantiated from the methodology's roles when it declares
any; the analysis supervisor's `_resolve_agent_keys` picks agents whose
role has `analysis: true` ahead of the legacy hardcoded agent pair, when
no configured team has analytic members.

A plugin can extend this with its own delegation and team-composition
model — see the "Plugins" section above.

## CLI Reference

| Command | What it does |
|---------|-------------|
| `spec-editor init` | Create new project |
| `spec-editor run` | Launch agent dialogue |
| `spec-editor run -r N` | Run exactly N rounds |
| `spec-editor demo` | Quick demo (no LLM needed) |
| `spec-editor view` | Interactive Mermaid graph |
| `spec-editor status` | Element and metric summary |
| `spec-editor validate` | Check reference integrity |
| `spec-editor export` | Export to SRS/TRLC/OpenAPI/Jira |
| `spec-editor analyze` | Analyze new requirements for duplicates |
| `spec-editor mcp` | Start MCP server |
| `spec-editor decisions` | View architecture decisions |
| `spec-editor diff --run\|--change\|--element\|--since` | Show a ChangeSet: what changed, in exactly one scope |

A commercial plugin can add further commands on top of these — see the
"Plugins" section above.
