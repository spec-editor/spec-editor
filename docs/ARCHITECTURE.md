# Architecture

<!-- @implements COM-613 -->
<!-- @implements REQ-010 -->

Spec Editor turns requirements documents into structured specifications
using multiple AI agents in debate.

## Pipeline

```
sources_raw/*    →  [ingestion]  →  source/*.md   →  [spec-editor agents start]  →  aspects/*.md
(PDF, chat logs)     (auto)          (cleaned)          (agents debate)      (structured spec)
```

Ingestion runs automatically on `spec-editor agents start`:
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

### LLM Providers and the Coding Backend

<!-- @implements COM-1461 -->
Every LLM call is built from one provider factory decision (COM-194). For a
coder run, the routing rung is the only source of the coding backend: the
rung in `delivery/routing.yaml` names an `llm.models` record in
`config/llm.models.yaml`, and that record's provider (claude-code, ChatGPT or
another known backend) is the backend of the attempt. There is no
`coding.backend` setting in `local.yaml` or anywhere else. The chosen
backend is recorded as `provider` in the run's `run/start` journal entry.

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
schema: a declared attribute name becomes an `attributes` entry and a declared
relationship type name becomes a relationship. Unclassified strings and lists
of strings are treated as relationships; other values become attributes.
`write_element`'s `attributes` parameter is validated against the methodology
and coerced to the declared type; `run_validate` reports undeclared attributes
or type mismatches as warnings (`attribute_undeclared`, `attribute_type`), not
errors — invalid or unknown attributes are stored losslessly rather than
rejected.

**External channel sync (inbound).** `spec-editor source add --channel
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
both). The `element_versions` projection
(`src/journal/projections/element_versions.py`) folds these into, per
element, a version list (`{seq, ts, run_id, agent, action, before_hash,
after_hash}`) and a `current_hash`.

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

90 tools exposed via Model Context Protocol. External AI agents (Claude Code, Zed, Cursor)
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
A plugin can register further subsystems this way — e.g. the plugin adds
`templates:`/`enforcement:` for its architectural code-generation feature.

### Plugins (`src/hooks.py`, `plugins/`)

The OSS core works only with the requirements model; anything beyond that
belongs to a plugin (today: a private plugin, gitignored).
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
| episodic | Bounded FTS5 recall over useful journal kinds, `<project>/runtime/events.db` search tables | on demand | automatic |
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
  episodic_limits:
    payload_max_chars: 2000
    retention_days: 30
    max_bytes: 134217728
    daily_growth_bytes: 40000000
```

Episodic recall uses one indexer per project, a cross-process lock, WAL,
and one short-lived connection at a time. Agent initialization does not
index events. The primary-key high-water mark commits with each batch;
database errors skip the pass without resetting it. Only useful event
kinds are retained; payload text is truncated before FTS indexing, old
rows expire, and SQLite page limits bound file size and daily growth.
FTS5 is required. `RoleMemoryProvider` supplies episodic recall once per
turn; journal element queries use the journal's separate subject index.

Set `memory.episodic: false` to stop recall and opening the episodic
database. To replace an existing index, keep that setting false and run
`spec-editor memory rebuild-episodic --path .`. This explicit maintenance
operation builds a new database from the journal, enforces unique event
sequences and `(element, seq)` pairs, and publishes it atomically. It leaves
memory off; set `episodic: true` after a successful rebuild. An index with
the old schema is refused until rebuilt.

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
`AllRoutesSuspendedError` rather than trying a suspended route as a last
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
any. Analysis roles are marked with `analysis: true`.

A plugin can extend this with its own delegation and team-composition
model — see the "Plugins" section above.

## CLI Reference

| Command | What it does |
|---------|-------------|
| `spec-editor init` | Create new project |
| `spec-editor agents start` | Start the agent workers |
| `spec-editor demo` | Quick demo (no LLM needed) |
| `spec-editor view` | Interactive Mermaid graph |
| `spec-editor status` | Element and metric summary |
| `spec-editor validate` | Check reference integrity |
| `spec-editor export` | Export to SRS/TRLC/OpenAPI/Jira |
| `spec-editor source add` | Add a requirement source (`--analyse-now` analyses it at once) |
| `spec-editor mcp` | Start MCP server |
| `spec-editor diff --run\|--change\|--element\|--since` | Show a ChangeSet: what changed, in exactly one scope |

A commercial plugin can add further commands on top of these — see the
"Plugins" section above.


## Settings: three places

`src.config.layered_settings.load_settings` is the single entry to settings.
Layers, later over earlier: package defaults, the installation host element
(`HOST-*` with `installation: true` in the home project; machine facts),
the project's `local.yaml` (policy only), `~/.spec-editor/user.yaml`
(accounts by alias, licence key, secrets, UI preferences, never a token),
environment (`SPEC_EDITOR__<KEY>`). `validate` reports misplaced keys
(`check_misplaced_settings`); `spec-editor migrate settings` moves them and
journals the move.

## Directory Layout: Three Tiers

Spec Editor separates the **single installed package**, **host-level user
state**, and **each independent project workspace** so multiple projects can
share one installation without mixing read-only defaults, user credentials, or
ephemeral runtime data:

```text
A. Installed spec-editor package (single read-only instance)
   <install_root>/
   ├── src/                                  # Runtime, CLI, MCP server, engine
   └── data/                                 # Shipped read-only catalog defaults
       ├── roles/<role>/SOUL.md              # Default role identities (read-through fallback)
       ├── skills/<skill>/SKILL.md           # Shipped skills
       ├── methodologies/                    # _kernel.yaml, lean.yaml default
       ├── profiles/                         # oss.yaml, full.yaml, and tier profile presets
       └── spec_packs/                       # Bundled Spec-Pack catalog

B. User-global home (single host, shared across projects)
   ~/.spec-editor/
   ├── user.yaml                             # Accounts by alias, licence key, UI preferences
   ├── credentials/                          # Provider keys/tokens (never committed)
   ├── spec_packs/                           # Installed Spec-Pack cache
   └── adaptive/                             # Optional cross-project promoted skills (governed mode)

C. Per-project workspace (<project_root>/, N independent projects)
   ├── methodology.yaml                      # Git-tracked project methodology selection
   ├── aspects/                              # Git-tracked specification elements
   └── .spec-editor/                         # Gitignored per-project overrides & runtime state
       ├── roles/<role>/SOUL.md              # Optional role identity override (falls back to A/data/roles/)
       ├── skills/<skill>/SKILL.md           # Optional project-local skills
       ├── logs/                             # project_logs_dir()
       ├── cache/                            # project_cache_dir()
       └── runtime/                          # project_runtime_dir()
           ├── tracestorage/events.sqlite    # Unified journal & trace store
           └── adaptive/                     # live_stats, adaptation_journal, reflection/observer state
```

> **Legacy compatibility:** `src.config.project_runtime_paths.project_runtime_dir()`
> resolves to `<project>/.spec-editor/runtime/` for all new projects. Top-level
> `<project>/runtime/` (and `<project>/logs/`) are used only as a fallback when
> they already exist and `.spec-editor/runtime/` does not.

## Old trace map (TraceMapView)

Under REQ-178 and REQ-180, Design × Graph offers Traces (`view=trace`) and
Model (`view=atlas`), both opening the embedded Atlas. The old `TraceMapView`
stays registered only for Run × image until Atlas run views exist. Its
[`lifecycle` registry entry](../packages/frontend/src/shell/timelineSection.ts)
mounts `RunImageView`, which renders `TraceMapView`, at
`?time=run&media=image&view=lifecycle`.

The old trace map is not reachable from Design × Graph, including when an older
Atlas bundle shows the traces availability notice. The old graph editor is not
restored.

Both tiles register the same host-chrome component. Its host root is marked with
`data-spec-id="REQ-178"` and `view-trace` or `view-atlas` for the active tile;
`view-trace` in Design × Graph identifies embedded Atlas. The host passes a mount-time
`initialView`; Traces requests `representation: 'traces'` and, when the optional
`atlas.loadPrepared` catalogue supplies one, the prepared view's ID. Atlas starts
with the default view. Once a prepared view is open, tile switches control its
`representation` without remounting it. Opening a different prepared view or
project creates a new mount keyed by project and view. `onViewChange` keeps the
selected tile and `view=trace` / `view=atlas` in step, including browser history.
Both matrix tiles carry `data-spec-id="REQ-178"`. The acceptance scenario enters
Design × Graph from Run × image, clicks Traces and Model, then checks that Back
restores each tile before returning to the previous Run section:

```sh
packages/e2e/run.sh --no-report --grep @design-graph-two-views --reporter=list
```

Atlas bundle version 0.2.0 introduces these navigation options. Earlier bundles
show the dismissible traces notice in the host toolbar. With a current bundle,
an unavailable representation resolves to map and Atlas provides its dismissible
view report; the host follows the resolved representation. Without a prepared
catalogue containing traces, requesting Traces therefore opens map with that
report. The host does not manufacture a prepared view or use a tile ID as a
prepared view ID.

Journal consolidation (COM-2136, COM-2137; analysis SRC-1282): events,
projection checkpoints and the bounded FTS5 search index share
`runtime/events.db` with WAL. Search retains only allowed kinds and truncated
searchable fields, not whole event payloads. All journal consumers use
`src/journal/reader.py`; cold history is the single `runtime/journal_archive.db`
attachment. Operation events retain their separate store (COM-1058).

With the engine stopped, run `spec-editor migrate journal-store -p . --yes`.
This snapshots the old SQLite databases using SQLite backup (including WAL),
merges and verifies event history, rebuilds projections/search and retires the
JSONL, JSON projection and separate FTS artifacts. Failures restore the snapshot.
`runtime/migrations/journal-store-report.json` records before/after disk bytes,
store/FTS bytes, and measured milliseconds for `load_card`, `list_all_elements`
and `delivery_board`, with the sampled element ID. A missing element ID denotes
an empty model. Sizes exclude the offline rollback snapshot, whose bytes are
reported separately. Read times are one fresh-cache sample per operation, not
performance guarantees. The migration is explicit and journaled (REQ-010).

To reverse before resuming writes, run
`spec-editor migrate journal-store-rollback -p . --yes`. It restores the offline
`runtime/migrations/journal-store-rollback.zip`; this backup is never a reader
source. An interrupted migration leaves this snapshot for explicit rollback
before retry. Rollback restores the pre-migration state, so perform it before
new writes. Preview either command with `--dry-run`.

---

### Modular Capability Boundaries & Topology Presets (Post-v2.1.0 Roadmap)

Spec Editor separates the **open core** from installable execution, governance,
and domain-knowledge packages through four orthogonal mechanisms (no codebase
fork required):

1. **Pre-import Plugin Profiles (`data/profiles/*.yaml`) & Capability Points (`src/modules.py`):**
   - `modules.execution`: lightweight single-task local execution (`solo`, file-backed queue, zero background daemons) vs. autonomous multi-role execution plugins.
   - `modules.widget_bridge`: local/webhook capture via `@spec-editor/sdk-web` and `@implements` / `data-spec-id` bindings vs. store-and-forward inbox relays and interactive clarification dialogs.
   - `modules.governance`: basic owner approval vs. full declarative `org_governance` YAML DSL enforcement (Team Topologies circles, roles, posts, DACI authority caps, guardrails, and signed receipts).
   - `modules.placement`: local execution vs. distributed multi-host runners.
   - `modules.skills_memory`: static `SKILL.md` prompts vs. KPI-guarded adaptive skills and governed cross-project memory.
2. **Declarative Topology Presets (`org_governance`):** The same core abstractions scale from a single-user local loop (riding the user's flat-rate CLI subscription with zero server token cost) to multi-circle autonomous teams and federated organizations via declarative YAML presets.
3. **Installable Spec-Packs (`pack.yaml`):** Domain methodologies (beyond `_kernel.yaml` and a lean default methodology), `RequirementsModule` subgraphs (`src/mcp/module_library_catalog.py`), domain `SKILL.md` bundles, and gate policies ship as composable packs rather than hard-coded core files.
4. **Bounded KPI-Driven Meta-Control (Post-v2.2.0):** Self-improvement operates strictly as a closed, auditable control loop triggered by measured `kpi/deviation` events — emitting only whitelisted parameter/skill experiments (verified by independent checks, KPI guards, and automatic rollback) or human-gated `SRC-*` proposals, never unconstrained self-mutation.
