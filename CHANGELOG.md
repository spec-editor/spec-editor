# Changelog

All notable changes to Spec Editor will be documented in this file.

## [2.3.3] — 2026-12-29

Reliability, memory-efficiency, autonomy, and CLI ergonomics release on the 2.3 line (where `spec-editor reengineer` remains part of the free version).

### Added
- **Memory-efficiency Option A**: Bounded caches, footprint reductions, and process memory guardrails across long-running storage, journal, and delivery loops.
- **RSI priors & self-improvement upgrades**: Added phase-1 priors, LLM reflection/distillation behind learning triggers, auto-decision wiring on active delivery metrics, and executed-vs-skipped model KPI tracking.
- **Conveyor autonomy & `duty-coordinator` upgrades**: Added autonomous canary-hold resolution, operator-on-duty telemetry and recovery checks, and clearer separation of internal fire control vs. external monitoring.
- **CLI lifecycle ergonomics**: Added top-level `spec-editor start` / `spec-editor stop` / `--all` with upward project root discovery and automatic native receiver startup, plus `spec-editor account` enable/disable toggling.

### Fixed
- **Eliminated `_post_system_command` HTTP 403 `project_mismatch` storms**: Injected `X-Project-Key` headers in `src/storage/remote.py` (`_mcp_headers`) and passed `project_key` from `src/journal/store.py` (`_project_key_for_root`).
- **Stale-PID detection in native receiver readiness**: `_native_receiver_ready()` in `src/mcp/control_contour.py` now checks `_alive(pid)` so dead descriptor PIDs are never reported ready.
- **`agy` `gemini-4-carbon` effort normalization**: Added `normalize_agy_model_effort()` in `src/providers/antigravity_cli_provider.py` and `src/providers/antigravity_coding_client.py` to fold `--effort` into the model variant name.
- **`FilesystemStorage` sibling watcher/walk cache invalidation**: Added `_invalidate_sibling_walks()` in `src/storage/filesystem.py` to prevent stale sibling caches across instances sharing the same `_aspects_path`.
- **`delivery_board` uncommitted `delivery_state` fallback**: Added `_core_board_elements()` fallback in `src/mcp/journal_tools.py` without acquiring the writer lock.
- **Board/UI & CI hardening**: Cleaned up `server_handler.py` modular split (`< 1,500` lines), `trace_till_debug.py` shared storage boundary, early project binding for `reengineer`, pure-Python CI guards, and UI/board cleanup fixes.

## [2.3.2] — 2026-12-27

Feature & self-improvement release on the 2.3 line (where `spec-editor reengineer` remains part of the free version), adding capability-gated Tablet Web UI and Voice Input with Web Speech fallback, Feedback Widget end-to-end relay and Module Library integration, and Self-Improvement (RSI) & Trace-Till-Debug KPI closure upgrades.

### Added
- **Capability-Gated Tablet Web UI & Voice Input**:
  - Added backend entitlement gate for `/api/atlas/speech` and `/api/atlas/speech/status` (`paid_required: true` in OSS) in `src/mcp/server_http.py`, plus frontend capability store (`packages/frontend/src/shell/capabilities.ts`) hydrated from `/capabilities`.
  - Added tablet-responsive workspace layout, secondary toolbar collapse into `ShellToolsMenu` (`<= 1199px`), touch-target polish, and browser Web Speech API fallback (`plugins/atlas/src/voice/web-speech.ts`) in `VoicePanel.tsx`.
  - Fixed live Atlas `HTTP 403 project_mismatch` by forwarding `X-Project-Key` and `?project=<key>` on `/api/model/events` in `packages/frontend/src/shell/atlasHost.ts`.
- **Feedback Widget End-to-End Relay & Module Library Integration**:
  - Added hosted feedback relay (`plugins/publish_cloud/feedback_relay.py`) and `/sdk/spec-editor-sdk.js` serving on `publish.spec-editor.com`, plus `allowAnonymous` support in `packages/sdk-web/`.
  - Added Add/Enable/Remove controls in `ModuleLibraryCatalogView.tsx` and `src/mcp/module_library_catalog.py`.
- **Self-Improvement (RSI) & Trace-Till-Debug KPI Closure**:
  - Fixed `trace/evidence-attached` journal delivery (`delivery=True`) and element op-event fallback in `src/storage/trace_till_debug.py`.
  - Updated `src/journal/kpis.py` to track runtime `EXP-*` experiments (`runtime/experiments/EXP-*.json`), failed `run/end` repeat-failure signatures, and treatment/holdout cohorts across unified and legacy journal stores.
  - Upgraded `src/cli/commands_adaptation.py` bootstrap to fall back to shipped default SOULs, include failed `run/end` signatures, and distill actionable prevention rules.

## [2.3.1] — 2026-12-27

Patch release on the 2.3 line (where `spec-editor reengineer` remains part of the free version), restoring the 8-aspect `software` default methodology for `spec-editor init`, adding centralized privacy-preserving priors ingestion on `publish.spec-editor.com`, polishing the Share modal and Trace/Aspect UI, fixing duplicate feedback widget mounting, and resolving live KPI/RSI pipeline & code-review gate bugs.

### Added
- **Default 8-aspect `software` methodology (`data/methodologies/software.yaml` + 9 localized overlays)**: Restored the full 8-aspect software engineering methodology as the default for `spec-editor init` (while preserving `lean` and localized translation parity).
- **Centralized Priors Gathering (`plugins/publish_cloud/stats_mcp.py`)**: Mounted `POST /api/v1/stats/mcp` on `publish.spec-editor.com` (`stats_push`, `priors_pull`, admin-only `tester_funnel_status`) with closed Pydantic schemas, strictly separated authed vs. anonymous SQLite WAL stores, decayed per-source-capped priors aggregation, sliding-window rate limits, and non-sensitive `/health` stats.
- **Documentation quality & reengineer cost measurement**: Added `src/export/doc_quality.py`, `src/cli/reengineer_cost_measurement.py`, and `docs/ONLINE_DOCUMENTATION_PROPOSAL.md`.

### Fixed & Changed
- **Web UI & Feedback Widget (`SRC-BUG-2571`–`2577`)**:
  - Polished the **Share** modal with dedicated `.share-modal*` styling in `packages/frontend/src/styles/globals.css`.
  - Fixed duplicate shadow-DOM feedback widget mounting (`OssFeedbackWidget` yields cleanly when `@spec-editor/sdk-web` is active on `window.__specEditorProductSdk`) and wired hosted Vote/Boost controls.
  - Improved `TraceReport` rendering speed and `AspectDashboard` header layout (`<3s` render target, clean heading wrapping).
  - Updated `packages/sdk-web/` build, UI, and tests for panel/vote/boost parity.
- **Task records, RSI loop & KPI projections**: Fixed `src/journal/projections/task_records.py`, `src/task_data/task_collector.py`, `src/task_data/task_record.py`, and `scripts/check_public_tree.py` / `scripts/check_wheel_frontend.py` alongside resolving `plugins/publish_cloud/tests/test_publish_cloud_server.py` pytest basename collision.

## [2.3.0] — 2026-12-25

Release on the 2.3 line (where `spec-editor reengineer` remains part of the free version), introducing Hosted Publish Cloud (`publish.spec-editor.com`) powered by the shared Spec Editor frontend and Atlas WASM plugin, host-only Unpublish, live Figma-style team presence and unauthorized view cleanup, real-time Share progress reporting, publish latency optimizations, and conveyor/CI reliability hardening.

### Added
- **Hosted Publish Cloud (`publish.spec-editor.com`)**: One-click **Share** (`Share` → `Sharing <N>%` → `● Sharing`) in the web interface and `spec-editor publish` upload a secret- and PII-scrubbed snapshot (`zstd` compressed) to receive a free 7-day read-only link served via the real Spec Editor frontend and Atlas WASM plugin (zero UI duplication), with `spec-editor.com` favicon and SEO endpoints (`/robots.txt`, `/sitemap.xml`, OG/Twitter/canonical).
- **Host-only Unpublish**: `DELETE /api/v1/snapshots/{id}` (verified via SHA-256 hashed delete token and `hmac.compare_digest`), host-only local record storage in `.spec-editor/published.json` (mode `0600`), `GET /api/publish/status`, `POST /api/unpublish`, `spec-editor publish --unpublish [--snapshot-id]`, and an **Unpublish** button inside the Share modal that recalls active links without creating duplicate snapshots.
- **Live Figma-style team presence & unauthorized view**: Ephemeral WebSocket team rooms with live cursors and follow mode; shared `isUnauthorizedView()` helper hides authoring, publishing, voice, and operator controls (`Share`, `Edit`, `Methodology wizard`, `AxisMatrix`, `PipelineIndicator`, `ArchiveSourcesNotice`, `StandBanner`, `OssFeedbackWidget`) for anonymous viewers while preserving search, tree navigation, and read-only inspection.
- **Publish progress indicator**: Added `on_progress` callback in `export_publish_snapshot_bytes()`, thread-safe `GET /api/publish/progress`, and live percentage display with bottom progress bar on the AppBar **Share** button.
- **Modular capability boundaries & on-premise readiness**: Completed broader v2.3.0 architectural and Team/Enterprise on-premise scope items alongside archive directory cleanup.

### Fixed & Changed
- **Publish latency (`33.0s` → `~10.3s` warm)**: Added lowercase literal pre-checks and per-line scanning in `scrub_text`, single-pass canonical JSON assembly (`export_publish_snapshot_bytes`), 5-minute public-repo `HEAD` probe TTL caching, and `zstd` disk storage (`.json.zst`).
- **Inactive template agents in `pipeline_status`**: `roles_without_account` now skips inactive built-in default template agents (`analytic-1`, `analytic-2`, `vscode-copilot`) that are neither running nor configured in `local.yaml`/`agents.yaml`.
- **CI & pure-Python hardening**: Fixed `ruff` lint/format issues, `mypy` optional path narrowing, `noHexColours` CSS token usage, `publish --json` CLI tree parity, silent read-only projection folds, container `CARGO_HOME`, and pure-Python `test_journal` / `filesystem` storage guards.

## [2.2.0] — 2026-12-23

Release on the 2.2 line (where `spec-editor reengineer` remains part of the free version), consolidating the OSS feedback widget (`@spec-editor/sdk-web`), moving the solo execution loop and lean methodology cleanly into OSS core, adding board/features card freshness and Atlas loading/layout optimizations, and tightening vertical-split boundaries.

### Added
- **Unified OSS feedback widget (`packages/sdk-web/`)**: Canonical `@spec-editor/sdk-web` capture/feedback widget mounted in the OSS web shell (`OssFeedbackWidget`), supporting DOM element picking, captured app state context, scrollable submitted-items list with formatted timestamps, and `tested`/`confirmed` mapped to `done`.
- **Solo OSS loop & KPIs CLI**: Added `spec-editor fix` (using `presets/solo.yaml` and `FileTaskQueue`, routed through `gateway_complete`), `spec-editor stats kpis` with fixed-width terminal tables, and `data/methodologies/lean.yaml` (with localized overlays).
- **Board & Features freshness indicators**: Added card time-in-lane mini-bar and recently-changed spotlight on Delivery Board and Features views.
- **Atlas loading spinner & performance**: Added visible loading spinners for both initial compilation and layout calculation, reused a persistent `atlas.worker.js` with `jobId` queuing, coalesced SSE snapshot bursts, removed O(N²) loops in `buildAtlas`, memoized `_code_locations()` `is_file()` checks, and replaced maps/string keys/object heaps in `orthogonalRoute` with flat typed arrays (~43% faster layout).

### Fixed & Changed
- **Vertical split cleanup**: Separated enterprise/team presets, ArchiMate/Waterfall methodologies, and commercial spec packs out of OSS core; updated CI smoke init to use `lean` and synced all extension/plugin versions to `2.2.0`.
- **Atlas & CI hygiene**: Fixed `undefined-names` (`F401`), `ruff format`, `cargo fmt`, and `scripts/sync_agent_plugins.py` checks.

## [2.1.0] — 2026-12-22

Release on the 2.1 line (where `spec-editor reengineer` remains part of the free version), adding multi-language `@implements` runtime tracing SDKs, native Rust hot-path crates, the reorganized grouped CLI, declarative governance and routing DSL foundations, ArchiMate methodology support, and Web UI/reliability improvements.

### Added
- **Multi-language `@implements` runtime tracing SDKs**: Thin non-blocking runtime SDKs with zero-overhead no-op fallback when unattached for Python (`src/tracing.py`), TypeScript/JavaScript (`packages/sdk-ts/`), Rust (`crates/se-trace-sdk/`), Go (`packages/sdk-go/`), Java (`packages/sdk-java/`), and C# (`packages/sdk-csharp/`), plus cross-language trace parity tests.
- **Native Rust workspace crates**: Hot-path crates across `crates/` (`se-model-index`, `tracestorage`, `se-loop`, `se-server`, `se-trace-sdk`, `viz-core`, and `se-core-py` PyO3 bindings), including hardened WAL persistence/mmap and native `journal_query` fast-paths.
- **Grouped CLI**: Reorganized commands into `Project`, `Agents`, `Sources`, and `Export and integration` groups, with operator/inspection commands consolidated under `spec-editor ops` (`src/cli/commands_ops.py`) and deprecated flat aliases kept for transition.
- **Declarative governance & question-routing DSL foundations**: Added `org_governance` DSL/policy/audit modules and question-routing DSL/policy modules under `src/agents/` with unit tests.
- **ArchiMate methodology & demo project**: Added `data/methodologies/archimate.yaml` with localized overlays and `data/examples/archimate_demo/`.
- **Web UI enhancements**: Added incoming backlog/queues panels (`QueuesIncomingPanel`, `IncomingBacklogBreakdown`, `RoleQueuesTable`), archive visibility controls, and timeline view refinements.

### Fixed & Changed
- **Inbox element deep links**: Opening `?view=inbox&element=<MODEL-ID>` in the Web UI now renders the right-hand `<ElementDetail>` panel while preserving the dedicated inspector for `Q-*` question rows.
- **Reliability & process hygiene**: Added pre-`os.execv` cleanup of direct `multiprocessing` children in `src/mcp/engine_process.py` and full keyword-argument parity on `RemoteStorage.write_element()`.
- **Plugin compatibility & documentation**: Updated DeepSeek Harness plugin (`dsh-plugin-spec-editor`) peer dependencies for DSH `0.3.0-rc.1`, synced version `2.1.0` across all extensions/plugins, and refreshed `README.md` with Rust/SDK badges and the updated CLI reference.

## [2.0.3] — 2026-12-16

Release on the 2.0 line (where `spec-editor reengineer` remains part of the free version), hardening storage boundaries, methodology schema coverage, UI burndown/responsive views, duty automation, and multi-marketplace release publishing.

### Added
- **Storage boundary & remote operations**: Added `StorageAdapter.model_revision()`, `subtree_ids()`, `list_by_type()`, and `RemoteStorage.element_location()` with `get_element_path` fallback for `spec-editor agents status` and CLI tracing.
- **Methodology & milestones**: Added `sources.milestone` (`includes` links) and declared `sources.source.attributes.kind` values (`feature`, `bug`, `technical`, `check`), along with `reengineer` starting-rule checks (`test_reengineer_starting_rules.py`) and check templates (`COM-3026`).
- **Code duplication & impact analysis**: Added persistent duplication detector & store (`src/code_index/duplication.py`, `src/code_index/duplication_store.py`), MCP `duplication_report`, Atlas Traces duplication mode (`WID-166`/`WID-167`), and `impact` CLI command.
- **Opt-in onboarding telemetry & funnel**: Added first-run step recording (`src/journal/first_run.py`), privacy-preserving stats funnel (`src/journal/funnel.py`), error signature helpers, and telemetry extraction (`src/mcp/server_telemetry.py`).
- **Native Rust workspace groundwork**: Added initial `se-server` and `se-loop` workspace crates (`crates/se-server/`, `crates/se-loop/`, `src/native_parity.py`).
- **Delivery board & mobile UX**: Added delivery burndown view (`DeliveryBurndown.tsx`), milestone/confirmed-source card indicators, owner inbox responsive screens, and phone/tablet UI views.
- **Core bonus & contribution support**: Added open-core `bonus` plugin hook (`plugins/bonus/`), `contribution_runner`, and `bonus_credits` foundation.
- **Multi-marketplace release workflow**: Automated PyPI, VS Code Marketplace, DeepSeek Harness (`npm`), Claude Code (`uv.lock` sync), Antigravity zip, JetBrains, and GitHub Release publishing in `.github/workflows/release.yml`.

### Fixed & Changed
- **Clean CLI output & event flush**: Silenced spurious file-queue warnings on `get_queue_url` during `spec-editor reengineer` (`COM-2287`) and flushed CLI events cleanly on exit (`COM-2926`).
- **Duty & loop safety**: Added actionable `duty_limit_pause` options, `OWNER_ONLY_CLASSES` guardrails, automatic duplicate execution-loop detection and termination (`duty/duplicate-loops-stopped`), and `runtime_tools` subtree fallback compatibility.
- **CI stability**: Gated strict wall-clock storage/startup benchmarks behind `@pytest.mark.perf` and resolved `ruff`, `ruff format`, and `mypy` findings across `src/` and `tests/`.

## [2.0.2] — 2026-12-15

Patch release on the 2.0 line (where `spec-editor reengineer` remains part of the free version), fixing installed-wheel acceptance verification, CI test isolation, and release workflow token guards.

### Fixed
- Resolve installed `spec_editor` package namespace cleanly inside `tests/test_new_project_from_zero.py` when `SPEC_EDITOR_ACCEPTANCE_INSTALLED=1`.
- Filter background `op/finished` events in `tests/test_duty_pass_failure_com1931.py`.
- Skip VS Code Marketplace upload with a warning when `VSCE_TOKEN` is unset in `.github/workflows/release.yml`.

## [2.0.1] — 2026-12-15

Maintenance release on the 2.0 line (where `spec-editor reengineer` remains part of the free version), adding Antigravity and DeepSeek Harness integrations, Claude Code directory metadata, and CI stabilization.

### Added
- Added Antigravity (`packages/antigravity-plugin/`) and DeepSeek Harness (`packages/dsh-plugin/`) plugin bundles plus `spec-editor mcp install --client antigravity|deepseek-harness` adapters.
- Prepared Claude Code plugin directory metadata and 512×512 icon (`assets/icon.png`), plus Antigravity Marketplace bundle logo (`assets/logo.svg`), `displayName`, and `suggestedPrompts`.

### Changed & Fixed
- Stabilized GitHub Actions CI isolation, timeouts, and burst bounds; gated strict wall-clock timing benchmarks behind `@pytest.mark.perf`.
- Removed outdated `docs/demo.gif` and legacy GitHub Pages configuration.

## [2.0] — 2026-12-08

<!-- @implements COM-613 -->
<!-- @implements COM-2018 -->
<!-- @implements REQ-010 -->

Public version number is now 2.0. `VERSION`, `pyproject.toml`, the editor extensions and the documentation all name 2.0.

Release 2.0 makes the base scenario work from the command line: in an existing project folder, `spec-editor init` (every question has a default) creates the model, and `spec-editor reengineer`, part of the free version, then models the code that is already there. The CLI was reorganised into command groups, the journal moved to a single SQLite store, and the documentation now names only commands that exist.

### Added

- `spec-editor init` is interactive with a default for every question: provider and models (including `claude-code` and ChatGPT subscription), module choices, catalog or generated methodology and its language, and hosts. It can add a Claude Code login (with its own configuration directory) to the model pool, and, at the end, offers MCP registration separately for each detected client (claude-code, codex, vscode, opencode and the others), naming the file it would write; every offer defaults to no. In a folder that already holds code it creates only the model, not `source/`, `tests/` or a git repository, and ends with a table of next commands.
- `spec-editor reengineer [CODE_DIR]` models the existing code of a folder (default: the current one). It prints the scope first, shows progress by phase (`--phases structure,devops,api,ui,behaviour`, `--deep`), waits without a fixed timeout, and ends with the elements written per aspect and the coverage. Exit code 0 means done, 2 partial, 1 failed; in a folder that is not a project it prints one hint to run `spec-editor init` and creates nothing. `--dry-run` only describes the scope. Reengineering is part of the free version.
- `spec-editor mcp install [--client NAME | --all] [--remove] [--dry-run]` registers the project's MCP server in claude-code, claude-desktop, codex, gemini, cursor, vscode, windsurf, zed, opencode or jetbrains. It writes only its own entry, is idempotent, and reports the file and the change.
- `spec-editor ui` serves the built web interface on 127.0.0.1 (default: the port of the project's registry record; `--port`, `--no-open`, `--json`), attaches to the project's MCP server or starts one, prints the address and opens the browser. The frontend ships inside the Python package.
- `spec-editor source` group: `add` (file, inline text, or `--channel type[:name]`; every added source is analysed automatically, elements and links reach the model and questions reach the Inbox), `list`, `sync`, `listen`, `import`, `archive`, `unarchive` and `cleanup`.
- `spec-editor element add` creates one element and prints `<id> <path>` (`--type`, `--title`, `--parent`, `--check`, `--dry-run`); `element write-many` writes several in one call.
- `spec-editor account` group: connect a ChatGPT subscription with `login`, `models`, `status`, `probe` and `logout`, or add an account of any provider with `setup` and list accounts and their project shares with `show`. No API key is needed.
- `spec-editor agents` group (`start`, `stop`, `restart`, `status`, `slots`, `cancel`) to run and inspect the project's worker processes (the workers come with the commercial plugin), and `spec-editor questions list|answer|dismiss` for agent questions.
- Element status `tested` between `reviewed` and `confirmed`: passing acceptance criteria settles an element as `tested`; `confirmed` means it was seen working in the running system. See `docs/STATUSES.md`.
- `spec-editor profile targets|capture` records CPU or GIL profiles of spec-editor processes into the project (Speedscope format).
- `spec-editor trace get|list|set`, `spec-editor config host|modules`, `spec-editor plugins list|enable|disable|set`, `spec-editor memory pending|approve|reject|rollback|log|rebuild-episodic` and `spec-editor stats tools` for host trace levels, hosts and module choices, plugin selection, role-memory approval and tool-usage statistics.
- `spec-editor validate --scope model|links|all` and `validate --fix` (moves misplaced element files onto their parent-chain paths). The commercial plugin has a user manual export, assembled from the model's scenarios and screens.
- Settings layers (package defaults, installation host, project `local.yaml`, `~/.spec-editor/user.yaml`, `SPEC_EDITOR__*` environment) behind one loader; `validate` reports misplaced keys and `spec-editor migrate settings` moves them.
- Episodic memory is a bounded SQLite FTS5 index with payload truncation, retention and size limits, switched off with `memory.episodic: false`.
- Opt-in OpenAI-compatible endpoints `/v1/chat/completions` and `/v1/models` for external chat clients (`SPEC_EDITOR__OPENAI_API__ENABLED=true`); both answer 404 while disabled.
- Claude Code plugin definition in the repository (`.claude-plugin/`, `.mcp.json`, skills `check-traceability` and `write-source`), and `scripts/check_plugin_submission.py` to verify it offline.
- Packaging: `make build-editor-packages` builds the VS Code, JetBrains and Zed packages from one snapshot, with checksums and a receipt. Python 3.11 to 3.15 is supported; embedding search is an optional `embeddings` extra.

### Changed

- Commands moved into groups with a single spelling: `run` is `agents start`, `analyze` is `source add`, `sync` is `source sync`, `methodologies` is `methodology list`, top-level `deprecate` and `restore` are `element deprecate` and `element restore`, and `questions` is now a group. Documentation names only commands that exist.
- Running `spec-editor` with no command opens a menu of actions (`--no-menu` prints the usage text; `--all-commands` lists every command).
- Quick Start uses `spec-editor init -p my-project --with-example`, `spec-editor ui` and `spec-editor source add`; the web interface is served by `spec-editor ui` (there is no `make web` target).
- The journal, projections and search index share one SQLite file with WAL (`runtime/events.db`). Move an existing project with `spec-editor migrate journal-store` (and `journal-store-rollback`); both support `--dry-run`, and the migration keeps a rollback snapshot and writes a before/after report.
- `spec-editor migrate` gained steps for settings, project identity, live evidence, markers, violates links and decision records, in addition to the earlier methodology and journal steps.
- The VS Code extension adds the `specEditor` server to the workspace-root `.mcp.json`.
- The composition profiles are `oss` and `full` (`SPEC_EDITOR_PROFILE=oss|full`).
- Sources and requirements have a documented lifecycle: fully delivered, partly delivered, obsolete, or cleaned up (`docs/STATUSES.md`).
- The VS Code extension, `plugin.json` and the documentation are at version 2.0.
- The README and documentation state that this is a beta version.
- Public documentation describes current formats without promises to read old formats; `docs/MIGRATION-1.4.md` is now the upgrade guide to 2.0.

### Fixed

- Documentation no longer lists commands or make targets that do not exist; the MCP port is read from each project's host record instead of being hard-coded.
- Commands that start the project's processes and then queue agent work wait until the project's MCP server answers, so the first `spec-editor reengineer` of a new project no longer fails before the server is up.
- The Claude Code login question of `spec-editor init` defaults to yes, so the default answers give the project a model account.
- `spec-editor source import` detects the file format when `--format` is not given, and `--dry-run` lists the elements it would write.
- Journal archival now indexes `journal_event_elements(seq)` so deleting archived rows runs in logarithmic time instead of scanning the side table on every row.
- Episodic index page-budget checks query SQLite `dbstat` per object name rather than scanning the entire journal database on each indexing batch.
- The MCP server core (`src/mcp/server.py`) was split into focused submodules behind a thin facade, and large-projection snapshot saves are deferred to the background projection writer after startup.

### Removed

- The `cloud-proxy/` directory.
- The `langgraph` and `langchain-core` dependencies.
- The old top-level commands `run`, `analyze`, `sync`, `methodologies`, `shutdown` and `decisions`, and `license cloud-balance`, replaced as listed under Changed.

## [1.4.0] — 2026-09-20

Summary of everything that changed in the open-source requirements-model editor since the last public release, 0.2.2. (Versions 1.0.0 through 1.3.0 were internal releases and were never published; this entry folds all of that work into one public release.)

### Added

- Methodology catalog and generator: `spec-editor methodology list` prints the bundled catalog (domain/tags/roles/aspects per template); `spec-editor init` matches a project's domain against it and proposes the best template, or generates a new one (`spec-editor methodology generate --domain TEXT`), always host-validated before anything is written.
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
- Plugin extension points: a `SpecEditorPlugin` base class covering HTTP routes, projections, event kinds, services, system commands, declared capabilities, a frontend manifest, and a VS Code contribution — plus composition profiles selected via `SPEC_EDITOR_PROFILE=oss|full` (`oss` loads the open-source core alone; `full` also loads entry-point and directory plugins), configured under `data/profiles/*.yaml`, that turn externally contributed commands and tools on or off as a group.
- `e2e-kit` (screencast capture) and a Playwright end-to-end suite covering the core flows; a mandatory CI job (`oss-core-only`) runs the core suite under the `oss` profile, to keep the open-source path independently green; a public-tree audit script (`scripts/check_public_tree.py`) flags files, non-English text, or missing `.gitignore` entries before a publish.

### Changed

- `element/changed` events carry `before_hash`/`after_hash`/`path` fields.
- `agents.yaml` declares `roles:` overrides, merged with the machine-owned `agents.composed.yaml` at load time.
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
- CLI: project initialization, validation, status, export, source management and MCP access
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
