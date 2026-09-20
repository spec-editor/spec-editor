# Upgrading from 0.2.x to 1.4.0

1.4.0 is the first public release after 0.2.2 — versions 1.0.0 through
1.3.0 were internal only and were never published, so this single guide
folds everything an existing 0.2.x project needs into one upgrade path.
Every step below is additive: nothing here is required to keep using Spec
Editor exactly as it worked in 0.2.2, and every new `local.yaml`/
`agents.yaml` key is optional. A separate set of features for running and
operating an implementation on top of a specification shipped internally
during 1.0.0–1.3.0 and has since moved out of this repository into a
private add-on (see `docs/PLUGINS.md`) — the open-source product this
guide covers is a requirements-model editor only, and none of that is
part of this upgrade.

## 1. Run `spec-editor migrate`

`spec-editor migrate` brings an existing project's `methodology.yaml` and
tooling conventions up to date with the current release. It's
idempotent — run it as many times as you like; anything already done is
reported as `SKIP`.

```bash
spec-editor migrate -p . --dry-run   # preview, writes nothing
spec-editor migrate -p . --yes       # apply, no confirmation prompt
```

What it does:

- Inserts any element/relationship types and attribute declarations your
  project's methodology is missing relative to the bundled template for
  the same methodology (a textual insert, not a reserialize), and bumps
  `version:` when the template is newer.
- Renames a project attribute that now collides with a reserved `Element`
  field to the template's resolved name.
- Inserts the top-level `domain:`/`tags:` header fields, and any `roles:`
  entries the template declares but your project lacks (see section 3).
- If `local.yaml` already lists environments under `environments:`,
  creates a matching `environment` element for each entry that doesn't
  already exist.
- Makes sure `journal/` is excluded from your `.gitignore` (anchored as
  `/journal/`, so it doesn't also match `src/journal/`).

Before any methodology edit, a timestamped backup is written —
`methodology.yaml.bak-<timestamp>` — and the new file is re-parsed and
verified before that backup is kept. See "Rollback" below to undo it.

## 2. Methodology v1 fields, the catalog, and the generator

Every bundled methodology template (`data/methodologies/*.yaml`) now
declares, on top of the aspects/element types a 0.2.x project already
has:

- **`parent:`** — an explicit element-type hierarchy per aspect (`null`
  marks a root type); root types are now derived from this instead of a
  positional heuristic.
- **`attributes`** — typed, titled attribute declarations per element
  type, read by the web UI's create/edit form and validated on write.
- **`domain:`/`tags:`** — a short description of the methodology's
  subject area, used to rank it against a project's own domain.
- **`roles:`** — named agent roles per methodology (name/title/
  description/skills/aspects), covered in section 3.

Two new commands go with this:

```bash
spec-editor methodologies                                # print the bundled catalog
spec-editor methodology generate --domain "..."          # preview a generated methodology
spec-editor methodology generate --domain "..." -o methodology.yaml --yes   # write it
```

`spec-editor init` uses the same catalog: describe the project's domain
and it either picks the best-matching template or offers to generate one
for you, unless you pass `-m/--methodology` to skip that entirely:

```bash
spec-editor init --non-interactive --domain "mobile banking"
spec-editor init --non-interactive --domain "..." --generate-methodology --yes
```

`methodology generate` never writes anything unless `-o/--output` is
given and confirmed (`--yes`, or an interactive prompt) — without `-o` it
only prints the proposed summary and YAML.

## 3. Agents and roles from the methodology

`agents.yaml` now has a v2 shape, detected when the file has a top-level
`version: 2`, a top-level `teams:` list, or any `agents:` entry with a
`role:` key — anything else (including a missing file) is read exactly
as before (legacy `agent_1`/`agent_2`/`orchestrator`). See
[`data/agents.example.yaml`](../data/agents.example.yaml) for the
annotated v2 schema.

If the methodology you pick declares `roles:` (the bundled `waterfall`/
`waterfall-ru` templates do, once migrated), `spec-editor init` writes a
v2 `agents.yaml` with one agent per role instead of the generic
two-agent default — using the reasoning/chat models from your `init`
answers, with every role joining one team.

Two fields you'll see on each agent (and on the `registry_get` MCP tool's
response):

- **`role_ref`** — the name of the role (in the methodology's `roles:`,
  or an `agents.yaml: roles:` override — later sources win on a name
  collision) this agent was instantiated from. Set automatically when
  `role:` matches a known role name.
- **`source`** — `"yaml"` for anything you defined in `agents.yaml`,
  `"default"` for the hardcoded fallback agents, `"composed"` for an
  agent instantiated from a role and persisted into
  `agents.composed.yaml`.

`agents.composed.yaml`, when present, is a machine-owned file with the
same `agents:`/`teams:` shape as `agents.yaml`, merged into the registry
at load time — never hand-edit it; your own `agents.yaml` is never
rewritten to create it.

## 4. `journal/`, projections, and element versions

`journal/` is an append-only, crash-safe JSONL event log — one file per
month (`journal/2026-09.jsonl`) — that every part of Spec Editor writes
typed events to. Pure, deterministic reducers ("projections") fold those
events into cached read-models; read them directly with the MCP
`journal_query`/`projection_get` tools, or disable both with
`SPEC_EDITOR_JOURNAL=0`.

One built-in projection, `element_versions`, is backed by a new
content-addressed store of every element version's raw text
(`journal/blobs/<sha256[:2]>/<sha256>.md`, deduplicated by hash); the
same pattern is available for binary attachments under `journal/assets/`.
Together they back:

```bash
spec-editor diff -p . --run RUN_ID
spec-editor diff -p . --change IMP-001 --json
spec-editor diff -p . --element MOD-001
spec-editor diff -p . --since 2026-09-01T00:00:00.000Z --agent AGENT_KEY
```

and the read-only MCP tools `changeset_get`, `element_at`, and
`element_versions`, plus a "Show History" command on any element in the
VS Code Reqs tree.

## 5. Memory providers, LLM profiles, and new `local.yaml` keys

Optional, additive `local.yaml` blocks (see `local.example.yaml` for the
commented, canonical copy):

```yaml
memory:
  backend: file          # file (default, ON) | none
  customer_limit: 1500   # chars, shared memory/CUSTOMER.md
  personal_limit: 2200   # chars, per-agent memory/agents/<key>/MEMORY.md
  episodic: true          # search over the journal
```

Kill switch: `SPEC_EDITOR_MEMORY=0` disables memory regardless of
backend; once enabled, your project gains `memory/CUSTOMER.md` and
`memory/agents/<key>/MEMORY.md`.

`agents.yaml`'s v2 `llm_profiles:` block (section 3) replaces one
hardcoded model per agent with a named, reusable fallback chain of
`{provider, model}` routes, with automatic suspension of a route after
repeated failures; health/suspension state is kept in
`.spec-editor/llm_health.sqlite`.

A new provider, `claude-code`, calls your locally installed `claude` CLI
instead of an API:

```yaml
llm:
  provider: claude-code
  model: sonnet     # or: opus, fable, haiku — see `claude --help`
```

Authenticate once with `claude login` — no API key needed.
`spec-editor init` skips the API-key question outright when you pick
this provider at setup. See `docs/FAQ.md`, "Can I use my Claude Code
subscription instead of API keys?", for the full write-up, including its
two limits (no function-calling, no `temperature`/`max_tokens` control).

Cost accounting reads `data/llm_prices.yaml`, overridable per project
with a `local.yaml: llm_prices: {"my-provider/my-model": {input_per_m:
1.20, output_per_m: 4.80}}` block — merged on top of the bundled table,
project entries win.

## 6. Rebuilding the VS Code extension

The web frontend (`packages/frontend`) is served straight from source —
nothing to regenerate there for local development. The VS Code extension
bundles its webview at build time, so rebuild it after upgrading:

```bash
cd packages/vscode-extension
npm install
npm run build          # or: npm run package, to also build and install a fresh .vsix
code --install-extension spec-editor-vscode-1.4.0.vsix
```

Restart `spec-editor mcp` after upgrading so it picks up the
`get_methodology`/`write_element` changes in section 8.

## 7. Web UI

For local development, the frontend still runs with `next dev`
(`cd packages/frontend && npm run dev`, `http://localhost:3000`). For a
built, static copy served next to a long-running MCP server, use:

```bash
make dev-http   # MCP server over HTTP, 127.0.0.1:8088
make build      # next build (static export)
make web        # serves packages/frontend/out on 127.0.0.1:3080
```

Nothing about an existing project needs to change for the web UI upgrade
— element create/edit/delete now use a methodology-driven form (built
from the `attributes` declarations in section 2), and the sidebar tree
doubles as the aspect selector.

## 8. Behavior changes to know about

- **`get_methodology` returns more.** Its response now includes each
  element type's declared `parent`/`attributes` and the methodology's
  `roles` — additive; nothing reading this response needs to change.
- **`write_element` no longer wipes `attributes` on update.** A call
  that omits `attributes` now keeps the element's existing ones (the
  same rule already applied to `tags`/`content`/`derived_from`) instead
  of clearing them. Pass `attributes: {}` explicitly if you relied on
  the old behavior.
- **`--json` quiet mode.** Any command line containing `--json` (or
  `SPEC_EDITOR_QUIET=1`) suppresses the `Project: <path>` banner and
  redirects log output to stderr, so JSON on stdout stays parseable.

## 9. Rollback

- Restore the pre-migration methodology:
  `mv methodology.yaml.bak-<timestamp> methodology.yaml`.
- Delete `journal/blobs/` (and/or `journal/assets/`) to discard stored
  element-version content — the journal itself and every projection keep
  working; `diff`/version tools simply have nothing to show for elements
  written before you re-enable it.
- Delete `agents.composed.yaml` to remove every agent ever instantiated
  from a role — your own `agents.yaml` is untouched.
- Reinstall the previous `.vsix`
  (`packages/vscode-extension/spec-editor-vscode-0.2.2.vsix`, if you kept
  it) to go back to the 0.2.2 extension build.
- `agents.yaml`/`local.yaml`/`memory:` changes are your own edits — revert
  them with git, same as any other configuration change.
