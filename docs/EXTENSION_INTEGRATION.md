# Extension API Integration Plan

**Date**: 2025-06-11
**Status**: In progress

## Build packages from a pinned revision

Run `make build-editor-packages PINNED_BUILD="$HOME/.spec-editor/builds/se/current"`
to build the VSIX, JetBrains plugin ZIP and Zed extension ZIP from one snapshot.
The command resolves `current` once, builds in a temporary directory, and prints
each package's full revision. Artifacts and a `packages.json` receipt with SHA-256
checksums are written to `dist/editors/<revision>/`. Each package also contains
`revision.txt`; the VS Code and JetBrains webviews are freshly exported from that
same snapshot. Nothing is installed or published by this command.

The snapshot must contain the editor sources, frontend, scripts, and the local
`e2e`/`e2e-kit` build dependencies. Installed plugin UI sources used by the
frontend's typecheck are copied from that same snapshot. An incomplete snapshot
is rejected; create a new pinned build before packaging it.
Prerequisites are Node.js 22.12+, npm, JDK 17+, Cargo and
the `wasm32-wasip1` Rust target. `make test-editor-packages` exercises the packaging
flow and verifies that all packages report and contain the same pinned revision.

## Overview

Spec Editor provides a unified MCP-based API that all editor extensions consume.
The architecture follows a **hub-and-spoke** model:

```
                  ┌─────────────────────────────────┐
                  │     spec-editor MCP Server       │
                  │     (Python, JSON-RPC/HTTP)      │
                  │     44 tools + SSE events        │
                  └────────────┬────────────────────┘
                               │
          ┌────────────────────┼────────────────────┐
          │                    │                    │
   ┌──────┴──────┐    ┌───────┴───────┐    ┌───────┴──────┐
   │   VSCode    │    │  JetBrains    │    │     ZED      │
   │  Extension  │    │  Extension    │    │  Extension   │
   │ (TypeScript)│    │   (Kotlin)    │    │ (Rust/WASM)  │
   └─────────────┘    └───────────────┘    └──────────────┘
          │                    │                    │
          └────────────────────┼────────────────────┘
                               │
                    ┌──────────┴──────────┐
                    │   Frontend (Next.js) │
                    │   Embedded WebView   │
                    │   McpClient + SSE    │
                    └─────────────────────┘
```

## Unified API: IEditorAdapter

Every extension implements the `IEditorAdapter` interface (Python: `src/ui/adapters/base.py`,
TypeScript: `packages/frontend/src/adapters/IEditorAdapter.ts`).

The adapter abstracts editor-specific functionality:
- **Project discovery**: finding `methodology.yaml` in workspace
- **File system**: read/write/delete/list files
- **Git**: history, diff, branches, checkout
- **UI**: info/warning/error messages, folder/file pickers
- **Config**: key-value editor configuration
- **Secrets**: secure credential storage (API keys)

### Implementation Status

| Adapter              | Language   | Status        | Notes                              |
|----------------------|------------|---------------|------------------------------------|
| `StandaloneAdapter`  | Python     | ✅ Complete   | CLI mode, local FS, git CLI        |
| `VscodeAdapter`      | Python     | ✅ Complete   | `src/ui/adapters/vscode.py` — env-based, uses filesystem + git CLI |
| `VSCode Extension`   | TypeScript | ✅ Complete   | Auto-detects Python, starts MCP, esbuild-bundled |
| `JetBrains Extension`| Kotlin     | 🔨 Scaffold   | Gradle config only, no source      |
| `ZED Extension`      | Rust/WASM  | ⚠️ Partial    | Slash commands, no MCP calls       |

## Extension Details

### 1. VSCode Extension (`packages/vscode-extension/`)

**Status**: ✅ Fully functional

**Features**:
- Auto-detects Python (configured → `python3` → `.venv/bin/python`)
- Auto-detects spec-editor installation (CLI → dev workspace → pip)
- Starts MCP server on `onStartupFinished` via HTTP transport (port 8088)
- 4 registered commands: Open Project, New Project, View Diagram, Validate
- Tree view sidebar for browsing specification elements
- Status bar item showing connection state
- Full-path binary resolution for all terminal commands

**Communication**: HTTP JSON-RPC to `http://127.0.0.1:{port}/mcp`

**Key files**:
- `packages/vscode-extension/src/extension.ts` — activation, MCP lifecycle, commands
- `packages/vscode-extension/package.json` — contributes, config, scripts

### 2. ZED Extension (`packages/zed-extension/`)

**Status**: ⚠️ Partial — slash commands display static text

**Architecture note**: ZED WASM extensions cannot make HTTP requests directly.
MCP integration happens through ZED's built-in `context_server` mechanism.
The extension's role is to:
1. Provide slash commands (`/spec`, `/spec-diagram`, `/spec-validate`)
2. Guide users through MCP server setup
3. Offer argument completions for productivity

**Current slash commands**:
- `/spec [elements|methodology|validate|status]` — spec browsing help
- `/spec-diagram [modules|user_scenarios|data_entities]` — diagram generation help
- `/spec-validate` — validation help

**Planned improvements**:
- [ ] Add `language_server_command` for MCP server configuration
- [ ] Auto-detect project path from worktree
- [ ] Rich argument completions based on actual elements (via context_server)
- [ ] Command to open spec-editor frontend in browser

**Key files**:
- `packages/zed-extension/src/lib.rs` — extension entry point
- `packages/zed-extension/extension.toml` — metadata
- `packages/zed-extension/Cargo.toml` — dependencies (`zed_extension_api = "0.7.0"`)

### 3. JetBrains Extension (`packages/jetbrains-extension/`)

**Status**: 🔨 Scaffold only — Gradle config exists, no Kotlin source

**Planned implementation**:
- Start MCP server on project open
- Tool window with JCEF browser embedding the frontend
- Settings page for Python path, MCP port, auto-start
- Integration with IntelliJ's git and file system APIs

**Key files**:
- `packages/jetbrains-extension/build.gradle.kts` — Gradle build config
- `packages/jetbrains-extension/src/main/resources/META-INF/plugin.xml` — plugin descriptor

### 4. Frontend (`packages/frontend/`)

**Status**: ✅ Core complete with shared design tokens

**Implemented**:
- `McpClient.ts` — MCP JSON-RPC client over HTTP
- `McpContext.tsx` — React Context for single MCP client instance
- `useSseEvents.ts` — SSE real-time event hook
- `IEditorAdapter.ts` — TypeScript adapter interface
- `styles/theme.ts` — Shared design tokens (colors, spacing, typography, constants)
- `components/ui.tsx` — Shared UI primitives (LoadingState, ErrorBanner, EmptyState)
- `MermaidDiagram.tsx` — Mermaid diagram renderer via `generate_diagram`
- `ElementTree.tsx` — Hierarchical element browser with search
- `ElementDetail.tsx` — Full element view with relationships
- `ValidationPanel.tsx` — Validation + metrics dashboard
- `pages/index.tsx` — Tabbed dashboard (Elements / Diagram / Validation)
- `next.config.js` — API rewrite proxy to MCP server

## Communication Flow

```
User action in editor
  │
  ▼
Extension command handler
  │  (TypeScript / Kotlin / Rust)
  ▼
HTTP POST to MCP server  (JSON-RPC 2.0)
  │  POST http://127.0.0.1:8088/mcp
  ▼
MCPHandler.process(request)
  │  Parse JSON-RPC, resolve tool
  ▼
Tool handler (Python)
  │  read_element, list_all_elements, generate_diagram, ...
  ▼
FilesystemStorage / IEditorAdapter
  │  Read/write YAML+Markdown elements
  ▼
JSON-RPC response
  │
  ▼
Extension renders result
  │  Tree view, diagram, validation report
  ▼
User sees updated specification
```

## SSE Real-time Events

The MCP server broadcasts events via SSE (`/events` endpoint):

| Event               | Trigger                              | Payload                                    |
|---------------------|--------------------------------------|--------------------------------------------|
| `element_updated`   | Element created/updated/deleted      | `{action, elementId, aspect}`              |
| `project_switched`  | project changed in the extension     | `{project, prevProject}`                   |
| `diagram_generated` | `generate_diagram` tool called       | `{aspect, diagram_type}`                   |
| `connected`         | New SSE client connects              | `{clientCount}`                            |

All extensions subscribe to these events for real-time UI updates.

## Port Standardization

Port **8088** is the default MCP port, but each deployed stand takes its ports
from its `HOST-*` element. In this project's local blue/green setup:

| Stand | Configuration | MCP port | UI port |
|-------|---------------|----------|---------|
| Pinned control build (blue) | `HOST-control` | 8088 | 3000 |
| Local preview build (green) | `HOST-local` | 8089 | 3080 |

The local deploy reads `HOST-local.attributes.mcp_port` and injects it into the
static export as `window.__SPEC_EDITOR_MCP_PORT__`; `McpClient` uses that value.
Next.js uses the supplied `SPEC_MCP_URL` for its `/api/mcp` proxy. Neither
frontend path hard-codes 8088. Changing the preview to 8088 would collide with
the control server; the deploy rejects that configuration.

An open preview tab can report `Failed to fetch` while a deployment stops and
restarts the green MCP listener. That message alone does not establish a wrong
port: check the configured host, listener and browser network failures.

Tests use distinct ports (9088, 18123) to avoid conflicts.

## CI/CD Pipeline (Phase 6)

```
GitHub Actions workflow:
  ├── Build & Test (Python)
  │   ├── ruff lint + format check
  │   ├── pytest (522 tests)
  │   └── coverage report
  ├── Build VSCode Extension
  │   ├── npm ci + tsc
  │   └── vsce package
  ├── Build JetBrains Extension
  │   └── gradle buildPlugin
  ├── Build ZED Extension
  │   └── cargo build --release --target wasm32-wasip1
  ├── Build Frontend
  │   ├── npm ci + next build
  │   └── next export
  └── Publish (on tag)
      ├── PyPI: spec-editor
      ├── VSCode Marketplace
      ├── JetBrains Marketplace
      └── ZED Extension Registry
```

## Migration Path

1. **Phase 1**: MCP server + VSCode extension functional ✅
2. **Phase 2**: Frontend components (Mermaid, ElementTree, validation) ✅
3. **Phase 3**: ZED extension slash commands ✅
4. **Phase 4**: JetBrains extension (Kotlin plugin + JCEF) ✅
5. **Phase 5**: CI/CD pipeline ✅
6. **Phase 6**: QA, E2E testing, polish 🔄
7. **Phase 7**: Marketplace publishing (workflow ready, needs secrets)

## Accessing MCP Tools from GitHub Copilot

The spec-editor MCP server registers **44 tools** that become available to GitHub Copilot
when the `.mcp.json` file in the workspace root defines the `specEditor` server.

### How to verify

After the VSCode extension activates and the MCP server starts, Copilot can call
the Spec Editor tools directly. The tools appear with the prefix `mcp_spec-editor-m_`
in the model's tool palette.

Key tools for code analysis and spec navigation:

| MCP Tool | Copilot name | What it does |
|---|---|---|
| `read_element` | `mcp_spec-editor-m_read_element` | Read a specification element by ID with all fields |
| `search_elements` | `mcp_spec-editor-m_search_elements` | Full-text search across all spec elements |
| `find_related` | `mcp_spec-editor-m_find_related` | Find elements related to a given element |
| `get_file_tree` | `mcp_spec-editor-m_get_file_tree` | List project file structure (skips node_modules) |
| `list_all_elements` | `mcp_spec-editor-m_list_all_elements` | List all specification elements |
| `get_methodology` | `mcp_spec-editor-m_get_methodology` | Get the methodology description |
| `run_validate` | `mcp_spec-editor-m_run_validate` | Run specification validation |
| `run_metrics` | `mcp_spec-editor-m_run_metrics` | Compute connectivity and quality metrics |
| `generate_diagram` | `mcp_spec-editor-m_generate_diagram` | Generate a Mermaid diagram for an aspect |
| `write_element` | `mcp_spec-editor-m_write_element` | Create or update a specification element |
| `add_relationship` | `mcp_spec-editor-m_add_relationship` | Add a relationship between elements |

### Prerequisites

1. `.mcp.json` in the workspace root must define `specEditor`. The VSCode extension
   adds it (merging into an existing file) on activation if missing.
2. The MCP server must be running (extension auto-starts it).
3. Reload the VSCode window after the first activation to pick up the tools.

### Troubleshooting

- If tools don't appear: check the MCP server is running on port 8088
  (`curl http://127.0.0.1:8088/mcp -X POST -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'`)
- If `.mcp.json` lacks `specEditor`: reload the window — the extension will create it
- If the server fails to start: check the output panel "Spec Editor" for errors

## Registering the MCP server in agent clients (`spec-editor mcp install`)

`spec-editor mcp install [--client <name> | --all] [-p <project>] [--dry-run] [--remove]`
writes only the spec-editor entry into the client's config (idempotent; other
servers and keys are untouched; `--remove` deletes only our entry). Without
`--client`/`--all` it acts on the detected clients. `spec-editor init` offers it at the end.
Each init question names the client configuration file, defaults to yes for
files inside the project folder and to no for files outside it, and previews
what it would add before changing an existing file; non-interactive init leaves
client configurations alone. Init defers installation
registry and port writes to service startup. Shared client files keep one entry
per project, and install reports the file and the change. Project-local client
files containing machine paths and `tasks/` are git-ignored.

Supported clients (`--client` names): claude-code, claude-desktop, codex, gemini,
cursor, vscode, windsurf, zed, opencode, jetbrains, antigravity, deepseek-harness.

## Workflow Skills in Coding Assistants

`spec-editor agents start --services` installs four workflow skills under
`<project>/.agents/skills/spec-editor-<name>/SKILL.md`:

- `spec-editor-read-context` — read requirements, components, and acceptance criteria before changing code
- `spec-editor-write-source` — file a `SRC-*` source element for a new need or bug
- `spec-editor-check-change` — check a change against touched elements' criteria and traceability
- `spec-editor-show-unproved` — show what acceptance criteria, bindings, or checks are still unproved

For detected assistants that read a different project skills directory instead of
`.agents/skills/`, `agents start --services` adds symlinks from that assistant's
skills folder to `.agents/skills/spec-editor-<name>`. Repeated runs refresh unedited
skills, keep user-edited files (naming them in the output), and `--dry-run` previews
changes without writing. `spec-editor agents stop --services` removes only the
installed spec-editor workflow skill folders and assistant links, leaving foreign
skills untouched.

### Tried Assistants

| Assistant (`CLIENTS` name) | Project Skills Directory | Discovery Mode | Trial Date |
|---|---|---|---|
| `claude-code` | `.claude/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `codex` | `.agents/skills/` | Direct read | 2026-12-16 |
| `gemini` | `.gemini/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `cursor` | `.cursor/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `vscode` | `.github/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `windsurf` | `.windsurf/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `opencode` | `.agents/skills/` | Direct read | 2026-12-16 |
| `jetbrains` | `.junie/skills/` | Symlink to `.agents/skills/` | 2026-12-16 |
| `antigravity` | `.agents/skills/` | Direct read | 2026-12-16 |
| `deepseek-harness` | `.agents/skills/` | Direct read | 2026-12-16 |

## Diff & Change History

Two commands, both resolving to a native `vscode.diff`:

- **`specEditor.showChanges`** ("Show changes") — on a run item in the tree:
  opens a QuickPick of the elements that run's `ChangeSet` touched, then
  diffs the picked element's before/after version.
- **`specEditor.showChangesForElement`** ("Show History") — on any element
  in the Reqs tree: opens a QuickPick of that element's own version
  history (`element_versions`), then diffs the two picked versions.

Both are backed by a `spec-editor-blob:` `TextDocumentContentProvider`
(`packages/vscode-extension/src/blobDocuments.ts`,
`vscode.workspace.registerTextDocumentContentProvider`) that resolves a
`spec-editor-blob:/<element_id>/<hash>.md?label=<before|after>` URI to one
stored element version's raw text via the `element_at` MCP tool — the
same read-only tool the frontend `DiffPanel`'s "open version" action uses.

A commercial plugin extends the core beyond the requirements model; the
extension points are documented in docs/PLUGINS.md.

## References

- [ARCHITECTURE.md](./ARCHITECTURE.md) — system architecture
- [readme_mcp.md](../readme_mcp.md) — MCP tools reference
- `src/ui/adapters/base.py` — Python adapter interface
- `packages/frontend/src/adapters/IEditorAdapter.ts` — TypeScript adapter interface
