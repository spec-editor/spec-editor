# Changelog

All notable changes to Spec Editor will be documented in this file.

## [1.4.0] — 2026-09-20

Summary of everything that changed in the open-source requirements-model editor since the last public release, 0.2.2. (Versions 1.0.0 through 1.3.0 were internal releases and were never published; this entry folds all of that work into one public release.)

### Added

- Methodology catalog and generator: `spec-editor methodologies` prints the bundled catalog (domain/tags/roles/aspects per template); `spec-editor init` matches a project's domain against it and proposes the best template, or generates a new one (`spec-editor methodology generate --domain TEXT`), always host-validated before anything is written.
- Methodology v1 fields — a declared `parent:` hierarchy per element type, schema-aware `attributes`, `roles:`, and a `domain:`/`tags:` header — plus `spec-editor migrate`, an idempotent command that upgrades an existing project to the current methodology and tooling conventions.
- Append-only journal (`src/journal/`): a crash-safe JSONL event log with on-disk cached projections, and read-only MCP `journal_query`/`projection_get`.
- Element versions and spec diff: content-addressed storage of every element version; `spec-editor diff --run/--change/--element/--since` and read-only MCP tools for element version history and diffs; a `DiffPanel` in the web UI, and a VS Code "Show History" command.
- Data-driven agent/team registry: `agents.yaml` v2 (LLM profiles with a fallback chain, per-agent budget and memory policy), with agent roles now sourced from the project's methodology instead of hardcoded.
- Memory providers: a file-backed provider (shared and per-agent memory files) and an episodic provider (journal search), behind a `SPEC_EDITOR_MEMORY=0` kill switch.
- LLM profile health tracking and a price table (`data/llm_prices.yaml`, project-overridable) driving cost accounting.
- `claude-code` provider: calls the locally installed `claude` CLI headless, authenticated by `claude login` — no API key required — paired with a lenient YAML repair pass for model output that breaks strict parsing.
- Content-addressed blob and asset storage for element version text and binary attachments.
- Web UI: the left sidebar tree doubles as the aspect selector; a grouped view switcher; pan/zoom/click/drill-down on the diagram with breadcrumbs; a trace map; inline element create/edit/delete with a methodology-driven form; hover/focus tooltips on every control; resizable left/right panels; `make web` serves the UI on a fixed port (3080).
- VS Code extension: element diff/history commands, and an optional module loader so a separately installed plugin can contribute its own commands without the core extension depending on it.
- Plugin extension points: a `SpecEditorPlugin` base class covering HTTP routes, projections, event kinds, services, system commands, declared capabilities, a frontend manifest, and a VS Code contribution — plus composition profiles selected via `SPEC_EDITOR_PROFILE=oss|pro` (`oss` loads the open-source core alone; `pro` also loads entry-point and directory plugins), configured under `data/profiles/*.yaml`, that turn externally contributed commands and tools on or off as a group.
- `e2e-kit` (screencast capture) and a Playwright end-to-end suite covering the core flows; a mandatory CI job (`oss-without-pro`) runs the core suite under the `oss` profile, to keep the open-source path independently green; a public-tree audit script (`scripts/check_public_tree.py`) flags files, non-English text, or missing `.gitignore` entries before a publish.

### Changed

- `element/changed` events gain optional `before_hash`/`after_hash`/`path` fields — purely additive; older stored events still read back fine.
- `agents.yaml` is still read exactly as before; a v2 file may also declare `roles:` overrides, merged with the machine-owned `agents.composed.yaml` at load time.
- CLI/MCP output is quieter under `--json`: the project-path banner and default log output are redirected to stderr so JSON stays parseable; also honors `SPEC_EDITOR_QUIET=1`.
- The in-memory element index now only rebuilds when the on-disk specification actually changed (a file-count/mtime fingerprint), instead of on every read.
- `get_root_types` derives root element types from the declared `parent:` hierarchy instead of a positional heuristic.
- Plugin discovery consolidated: the built-in channel plugin is discovered the same way as any other plugin, and a duplicated discovery loop no longer double-registers the same tools.

### Removed

- Code-repository, runtime-operations, and delivery-workflow features that shipped in the internal 1.0.0–1.3.0 releases have moved out of the core into a separate plugin; the open-source product is a requirements-model editor only. See `docs/PLUGINS.md` and `docs/PLUGIN-PROFILES.md`.

### Fixed

- `write_element` on an update silently wiped an element's `attributes` when the call omitted the field — it now inherits the existing attributes the same way it already does for `tags`/`content`/`derived_from` (an explicit `{}` still clears them).
- A first write to a projection's on-disk cache raced on a shared `.json.tmp` temp file name under concurrent writers — each writer now gets its own unique temp file.
- `.gitignore`'s `journal/` pattern was unanchored and also matched `src/journal/` (the journal source package) — re-anchored to `/journal/`.
- `_is_v2` misdetected a legacy `agents.yaml` written by `init` (an empty `role: ''`) as a v2 file; `save_composed` no longer nests an `extra` key one level too deep.
- A `tsc` compile error in the extension's question QuickPick (an untyped item resolved to `string`); the e2e test runner, ESLint flat-config setup, and several other `tsc` errors were also fixed.
- `FilesystemStorage`'s index rebuild raced under a multithreaded HTTP MCP server, intermittently showing zero elements in the frontend — fixed with an atomic index swap under a shared lock.

Version `1.4.0` everywhere; `spec-editor-vscode-1.4.0.vsix` built. See `docs/MIGRATION-1.4.md` for upgrading an existing 0.2.x project.

## [0.2.2] — 2026-09-01

### Added

- Agents tree in VS Code extension: Reqs/Agents tabs, team → agent → Chat/Incoming/Outgoing/Settings hierarchy, chat and settings webviews, Play/Pause toggles
- Consolidated `spec_editor_system` MCP tool (teams, agents, tasks, questions, chat, pause toggles)
- `build_artifact` element type + `builds` relationship in methodology, reengineer Phase 2, and devops skill
- Semantic code search via fastembed (ONNX, no external service), with non-blocking first-time indexing and background incremental re-indexing on code change
- Auto-capture of Copilot chat with cwd filtering and full preprocessing pipeline (spam filter + fact extraction + dedup)

### Fixed

- Semantic search silently returning empty results when embedding model was missing
- tree-sitter `Parser is unsendable` cross-thread crash in background indexing (subprocess isolation + thread-local parser cache)
- Nested `asyncio.run` in capture_requirement (spam filter/fact extraction never ran)

## [0.2.0] — 2026-07-04

### Added

- VS Code extension with MCP integration and WebView panel
- Frontend WebView (Next.js) with element tree, Mermaid diagrams, validation panel
- Supervisor graph for parallel multi-agent execution (LangGraph)
- Persistent agent workers with Redis task queues (coding, tester, devops, PM)
- Plugin system with setuptools entry points and dev-mode auto-discovery
- Pluggable backend architecture: Secrets (env, AWS, Vault), Auth (noop, Casbin, OpenFGA), Notifications (log, Slack, Telegram, email), Event Bus (Redis, NATS, memory)
- 7-language code traceability via `@implements` (Python, TypeScript, JavaScript, Go, Java, Kotlin, Rust)
- Code generation templates (SQLAlchemy, FastAPI, pytest, React, TypeScript interfaces)
- Architecture enforcement with auto-generated pytest tests
- Implementation framework with architectural patterns (hexagonal, clean, DDD, MVC)
- PM agent checks and automated code review
- Dry-run mode for safe agent experimentation
- Context compaction for long-running agent sessions
- SRC deletion protection with `_deleted/` archive
- Session manager with incremental runs and checkpoint resumption
- 345 tests (unit + integration)

### Changed

- Moved data files to `data/` package directory
- All LLM provider hardcodes replaced with env-var fallback chain
- Tree-sitter version constraints fixed

## [0.1.0] — Unreleased

### Added

- Multi-agent requirements engineering (Agent 1, Agent 2, Orchestrator)
- Methodology-aware specification (waterfall: 7 aspects, 18 element types)
- YAML-frontmatter storage with markdown content
- Bidirectional code traceability via `@implements` decorator
- 19 MCP tools for external AI agents (Zed, Claude Code, Cursor)
- CLI: `init`, `run`, `validate`, `status`, `export`, `analyze`, `questions`, `mcp`
- Ingestion pipeline: Telegram → preprocessor → analyzer → SRC elements
- TypeScript/JavaScript parser (tree-sitter AST)
- Python parser (stdlib `ast`)
- Word-level matching annotator for legacy code
- `verify_traceability` — full-project requirement coverage check
- `verify_implements` — single-file requirement verification
- `annotate_code` — auto-annotation of code with `@implements`
- Cost protection: per-element threshold, no-op detection, cumulative tracking
- Async question system (`questions.jsonl`)
- Batch classification (30 files/batch, ~40x API call reduction)
- Context compaction for long-running agent sessions
- SRC deletion protection with `_deleted/` archive
- Pluggable logging backend (`LogConfigBackend` ABC, `LocalYamlBackend`)
- Pluggable Secrets Provider (`env`, `aws_secrets`, `vault`, `noop`)
- Pluggable Event Bus (`redis`, `memory`, `nats`)
- Pluggable Notifier (`log`, `slack`, `telegram`, `email`)
- Pluggable Auth Provider (`noop`, `casbin`, `openfga`)
- Implementation Framework — 3-layer structured code generation:
  - Layer 1: Architectural Patterns (`hexagonal`, `clean`, `ddd`, `mvc`, `none`)
  - Layer 2: Coding Templates (Copier/Jinja2 with built-in hexagonal templates)
  - Layer 3: Architecture Enforcement (auto-generated `tests/arch/test_architecture.py`)
- `implementation_architect` skill — per-element implementation decisions stored on IMP-* elements
- Architect phase in cycle loop: INGEST → ANALYST → ARCHITECT → PM AGENT
- Element field `implementation_architect` for structured implementation decisions
- 154 tests (unit + integration)
