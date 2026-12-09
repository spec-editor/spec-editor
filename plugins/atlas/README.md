# Spec Editor Visualization

A visualization project for exploring requirements knowledge graphs whose elements, relationships, and rules come from a configurable methodology.

The central experience is exploring prepared slices of knowledge: navigate within an aspect, follow traces between aspects, and inspect coverage between the knowledge graph and code. Aspect views and scenario views share the same elements and selection.

The primary visual metaphor is one continuous zoomable knowledge map. Ontology aspects form regions with nested groups and elements. Specialized representations, such as an ER model or scenario flow, expand inside their region while the surrounding map remains available as context. A selected scenario can focus related knowledge across several aspects.

Navigation follows the Figma style of a continuous canvas: pan, zoom around the interaction point, enter a group, and return to the previous view. The active area occupies the viewport while a minimap preserves its position in the whole project. Camera movement and selection remain independent of scope and filtering.

Notation follows the domain and supplied semantics: UML for appropriate software structures and behavior, BPMN for business processes, and an explicit ER convention where useful for data. A projection compiler maps the ontology into each notation, validates its supported constructs, and retains links to the original records. See [UML notation](docs/uml-notation.md) for the software mapping.

**Data Entities** now expands an [ER data model](docs/er-data-model.md) with entity/attribute compartments, source-mapped associations, orthogonal routing, and selectable canonical fields. The canvas control switches between Crow’s Foot and UML data modelling while preserving selection, scope, and camera. Types, keys, multiplicities, and navigability are displayed only when supplied; the current source leaves its field types and domain cardinalities unspecified. Constraint-based placement and separate orthogonal routing lanes reduce connector congestion. Entities without declared data associations occupy a labeled region; their cross-aspect and field traces remain navigable in the inspector.

The first target is a standalone local application for thousands of elements and tens of thousands of links, with Spec Editor integration following the initial application. Coverage is one investigation supported through paired views and a matrix synchronized through shared selection. Touch navigation and push to talk commands support exploration, with short spoken summaries and follow-up questions.

Scenario demos using captured screens or a running UI belong to a later Spec Editor integration milestone.

An upstream LLM or analysis service prepares the slices, findings, coverage results, rankings, and summaries. This project focuses on their visual presentation and human interaction.

The first implementation is a Rust local host and a TypeScript/React browser canvas. Dependencies must use permissive open-source licenses. Desktop and touch-emulated browser journeys run automatically; physical touch-device evaluation remains part of the first milestone's acceptance.

Start with the [implementation plan](docs/implementation-plan.md) for the architecture and delivery milestones, and the [stack decision](docs/decisions/0001-rust-typescript-stack.md) for the Rust/browser boundary. The [library evaluation](docs/library-evaluation.md) compares researched projects and the remaining renderer experiments. See [implementation status](docs/implementation-status.md) for what works and what remains.

## Run locally

Requirements: Git and Python 3 (for the public-tree audit and tool checks), Rust/Cargo (tested with 1.94.1), Node.js 22.12+ (tested with 24.14), CMake, and a C++/Clang toolchain for local speech. Run browser commands from `plugins/atlas/`. The root Cargo workspace owns shared Rust crates.

```sh
npm ci
npm run dev
```

Open [localhost:5174](http://localhost:5174). The Rust host on port 4317 reads `../spec-editor2` by default. Its source capture is read-only and does not start Spec Editor or a Python process.

Ports and frozen harness captures can be configured through the environment:

| Variable | Default | Used by |
| --- | --- | --- |
| `VIZ_HARNESS_PORT` | `5401` | Harness HTTP server, plugin tests, preview and measurement tools. |
| `VIZ_PLUGIN_PORT` | `5402` | Plugin static server, harness runtime configuration and CORS. |
| `VIZ_WEB_PORT` | `5174` | Standalone Vite server, browser tests and preview tools. |
| `VIZ_BIND` | `127.0.0.1:4317` | Rust host binding, Vite API proxy, standalone tests and host tools. |
| `VIZ_SNAPSHOT_PATH` | `.local/embedding-real.snapshot.json` | Frozen HostSnapshot used by the harness, WASM parity and snapshot/patch measurements. |
| `VIZ_DETAILS_PATH` | `.local/embedding-real.details.json` | Matching frozen detail export served by the harness. |
| `VIZ_HOST_NODE_MODULES` | Receiving host, then sibling host (see below) | Host React/React DOM/xyflow dependencies for the harness build and license audit. |

Paths may be absolute or relative to `plugins/atlas/`; run browser commands from that directory. Use a matching snapshot/details pair. CLI path/URL arguments and the existing `VIZ_URL` overrides take precedence in tools that already support them. Port values must be integers from 1 to 65535; the three frontend ports must be distinct. `npm run dev:web` uses the configured port with strict binding. The Rust host and Vite proxy both use `VIZ_BIND`; wildcard host bindings become loopback origins for local clients.

Without a host dependency override, Atlas tries `../../packages/frontend/node_modules` inside the receiving tree, then `../../../spec-editor2/packages/frontend/node_modules` in the sibling checkout layout. Both paths resolve from `plugins/atlas/`. If neither directory exists, the harness build or license check fails with both attempted absolute paths. Set `VIZ_HOST_NODE_MODULES=/absolute/path/to/host/node_modules` for another layout; an invalid explicit override fails rather than falling back. The existing `VIZ_HOST_FRONTEND` directory override remains supported when `VIZ_HOST_NODE_MODULES` is unset. Standalone configuration does not require the harness host dependencies.

To run another harness beside the default ports, build once and then set the environment for the suite:

```sh
npm run build:plugin
npm run build:harness
VIZ_HARNESS_PORT=5541 VIZ_PLUGIN_PORT=5542 \
  VIZ_SNAPSHOT_PATH=/absolute/path/host.snapshot.json \
  VIZ_DETAILS_PATH=/absolute/path/host.details.json npm run test:plugin
```

The harness obtains its plugin origin from `/harness-config.json` at runtime, so changing ports does not require another build. Playwright reuses an existing server at its configured origin outside CI. For a fully separate standalone copy, set both `VIZ_WEB_PORT` and `VIZ_BIND` when running `npm run dev` or `npm run test:e2e`.

Harness startup checks its built entry, plugin assets and matching capture files before opening its ports. Missing inputs produce an error naming the files and build commands. Loading browser configuration requires no Cargo invocation.

Plugin build provenance records the commit named in `PROVENANCE.md` (the promotion compares it with the manifest), otherwise the current Git HEAD, plus the UTC build time and whether the build inputs have local changes. A copied tree records `dirty: true`. For a source export with neither, set `ATLAS_SOURCE_COMMIT` to its full revision; that build also records `dirty: true` because its inputs cannot be verified against a Git index.

`npm run check:public` audits the shared `crates/` and `plugins/atlas/` copy sets using the four current source-audit patterns. At a Git work-tree root it lists tracked and nonignored untracked files. In a nested copy or outside a work tree it walks the filesystem and applies `.gitignore` rules using Git. Both methods independently exclude generated directories at any depth: `dist`, `dist-plugin`, `dist-harness`, `test-results*`, `playwright-report`, `node_modules`, `target`, `.local`, `__pycache__`, and `.vite`, even when tracked or no ignore rules exist. Source files with those names and similarly named source directories remain auditable. The listing method is printed, and checking zero text files fails. A captured pattern set supports independent checkouts. Standalone and private adapter trees stay outside the copy sets. Only locale modules under `src/voice/locales/` are exempt from the Cyrillic rule. `npm run check` includes this audit and tool checks before the existing Rust/frontend checks. The [receiving setup](docs/embedding/migration.md#receiving-build-setup) lists recommended ignore entries and the required WASM CLI installation.

For local microphone commands, download the separate, pinned open model once with `npm run speech:setup`. Hold **Hold to talk** and release to run a command; **Read summary** uses an installed local voice. The shared search/command input and its labeled demo mode work without a model. See [voice interaction](docs/voice-interaction.md) for supported commands, contextual follow-ups, and secure-context requirements on touch devices.

For embedded local speech, build `cargo build --release -p viz-speech`. The separate service needs a model path and SHA-256, binds only loopback, and is reached through host callbacks. It does not need a graph host or download assets. See [the service hand-over](docs/embedding/host-api.md#supervised-local-speech-service).

To choose another project:

```sh
VIZ_PROJECT=/absolute/path/to/project npm run dev
```

Vite prints a local-network URL for a touch device on the same network; API requests pass through its proxy to the Rust host. Restart `npm run dev` to recapture source edits in standalone mode. Embedded Atlas receives live snapshots through the host API.

For a standalone production build served by the Rust host:

```sh
npm run build:standalone
npm run dev:host
```

Open [localhost:4317](http://localhost:4317). The host can also print capture diagnostics with `cargo run -p viz-host -- --inspect`.

## Current implementation

- Read-only, parallel Rust capture of methodology-aware Markdown, additive kernel composition, deterministic source fingerprints, and explicit capture/completeness information.
- Canonical elements and parallel relationship records with roles, metadata, source references, and unresolved targets; bodies and attributes fetched when inspected.
- A continuous nested atlas of all nine methodology aspects. Wheel/pinch zoom reveals and folds packages, elements, and class attributes according to their screen size, with hysteresis and viewport culling.
- A Rust-compiled, source-mapped UML document: components, classes/properties, use cases, activities/actions, artifacts, interfaces, deployment nodes, and typed relationships. The [software profile](profiles/software-waterfall-uml.json) declares the mappings and custom stereotypes.
- A Rust-compiled [BPMN task/sequence-flow subset](docs/bpmn-scenarios.md) for detailed scenarios. Directed layouts retain canonical step IDs, parallel flow records, disconnected-group notices, and lifecycle labels. Process flows remain available when selecting the scenario or a task.
- Stable atlas geometry built once in a Web Worker. Zoom, pan, and selection do not move established objects or rerun layout. Open/search/follow move the camera through the same map; Back restores its prior state.
- Native class fields remain selectable by canonical ID when folded into a compartment. A project minimap, shared inspector, parallel-record bundles, and explicit shown/total bundle counts retain context.
- A selected-element connection dock exposes incoming/outgoing types and cross-aspect destinations beyond the viewport. The searchable, paginated inspector reaches every captured record and follows endpoints with Back. See [connection navigation](docs/connection-navigation.md).
- Both element panels have visible × controls; Escape clears selection and closes them. Selecting another element reopens details while preserving scope and established geometry.
- Validated prepared-view JSON, four local fixture examples, explicit scope and independent lens controls, supplied annotations/findings/evidence, and document/producer-context export. Back restores the complete investigation; outside-slice destinations require an explicit scope action. See [the v1 contract](docs/prepared-view-contract.md).
- [Coordinated coverage](docs/coverage-workspace.md) with paired source/code hierarchies, a paginated matrix, shared row/column/pair selection, explicit assessment/freshness states, evidence, and reversible jumps into the map. Filters preserve the defined denominator; empty cells do not imply gaps.
- [Scenario investigations](docs/scenario-investigations.md): supplied cross-aspect UML paths with exact ordered records, reverse traversal and partial stops, plus linked gap/WIP/priority views, blockers, evidence, and reversible navigation. Canonical lifecycle state and producer rankings stay independent.
- Implementation follows declared code directories/files and retains canonical symbols inside them, including multi-file appearances. File-presence and inference labels distinguish current files, missing declarations, and unverified evidence. See [the code map](docs/code-map.md).
- A built-in lifecycle status layer with theme-aware colours, legend/counts and folded distributions, independent of analytical lenses. Embedded external overlays preserve the shell contract, numeric badge aggregation, toolbar/inspector slots and canonical navigation.
- Open embedded coverage from the host's model/code divergence callback, with explicit missing-annotation/path findings, declared graph counts and unloaded evidence states. See [the Trace Map mode hand-over](docs/embedding/host-api.md#external-diagram-overlays-task-5).
- Rust-generated TypeScript contracts and a permissive-license check over both lockfiles, including development/optional dependencies.

This implements documented UML and BPMN subsets over the current software methodology. Full UML/BPMN interchange, richer BPMN semantics, runtime topology, 3D layers and the receiving Spec Editor storage bridge remain outside this delivery. Embedded Atlas adds host-backed editing/pins, configurable voice and stable live updates; the standalone source stays read-only. Current view packages group references by hierarchy and ID ranges; they are separate from domain ownership.

See the running application previews: [scenario connections](docs/screenshots/scenario-connections.png), [implementation files](docs/screenshots/implementation-files.png), [UML overview](docs/screenshots/uml-overview.png), and [class detail](docs/screenshots/uml-data-detail.png). The [initial foundation preview](docs/screenshots/initial-overview.png) remains as a historical reference.

Try Data Entities in the sidebar, then pinch or use Ctrl/⌘+wheel to reveal its classes. Search `ENT-002` to focus the Relationship class and select its `source_id` field. Zoom out and back in: the inspector keeps the field selected as its row disappears and returns. Search `CON-069` to reach a deeply nested UI component.

Search `DSC-007` to follow its typed connections across aspects, or open Implementation to explore code folders. Connections are the default inspector tab; source Markdown and attributes are under Content.

Search `DSC-029` to see its connected BPMN tasks. The [scenario and runtime design](docs/scenario-runtime-views.md) describes richer BPMN detail and proposed UML deployment views for HOST environments. The [BPMN preview](docs/screenshots/bpmn-scenario.png) shows the implemented subset.

Open **Prepared views** in the top bar and load **Feedback scenario context**. Change the analytical lens, select **Show whole project**, or use Back to restore its slice. **Runtime review sample** demonstrates a partial set and explicitly supplied unknown evidence. These annotations/findings are marked as demo data. The loader accepts JSON files or pasted documents; downloaded example JSON and producer context provide the input boundary for an upstream service. See [the prepared-view preview](docs/screenshots/prepared-slice.png).

Open **Prepared views → Requirements to code · coverage demo** to explore [paired trees](docs/screenshots/coverage-paired.png) and [the matrix](docs/screenshots/coverage-matrix.png). Select a row, column, or cell; inspect parallel mappings and evidence; switch to **Matrix** on shorter screens. **Open … in map** follows a canonical element, and Back returns to the selected pair. Coverage results in this example are illustrative.

Open **Prepared views → Scenario traces and work · demo** for [scenario traces](docs/screenshots/scenario-traces.png), [WIP](docs/screenshots/scenario-work.png), and [priorities](docs/screenshots/scenario-priorities.png). Select a path or hop to inspect exact captured records and traversal direction; follow a work item into its trace or the atlas, then return with Back. Trace records are real; work findings, states, blockers, and ranks are illustrative.

The [command dock](docs/screenshots/voice-conversation.png) accepts speech or text such as `load scenario demo`, `show priorities`, `next step`, and `open CA-030`. Follow-up questions keep their selection/scope and expire when that context changes. Requests needing new analytics can be exported with the exact context for a prepared-view producer.

## Verification

```sh
npm run check
npm run test:rust
npx playwright install chromium
npm run test:e2e
```

Browser tests use the real sibling Spec Editor project and include desktop and touch-emulated Chromium. They do not establish physical tablet/browser performance. The license inventory is generated with `npm run licenses -- --write`; see [third-party notices](THIRD_PARTY_NOTICES.md).

With the production build served by the Rust host, `node tools/capture-previews.mjs` checks canonical source IDs and every atlas mapping, then refreshes the application screenshots.

For a development-only compatibility check against Spec Editor's authoritative Python parser, start the app and run:

```sh
PYTHONDONTWRITEBYTECODE=1 ../spec-editor2/.venv/bin/python tools/check_spec_editor_parity.py ../spec-editor2
```

Python is used only by this reference check, not by the application.

See [Feature discovery](docs/feature-discovery.md) for the existing model, proposed features, implementation options, and questions to resolve before the first prototype.

See [Prepared views](docs/prepared-views.md) for a draft boundary between upstream analytics and the visualization.

See [Canvas interaction](docs/canvas-interaction.md) for navigation rules and three UML concept states: [project overview](docs/concepts/canvas-overview-uml-v1.png), [entering a large aspect](docs/concepts/canvas-detail-uml-v1.png), and [following a relationship](docs/concepts/canvas-follow-uml-v1.png).

See [Layered views](docs/layered-views.md) for an experimental 3D projection with one graph plane per aspect: a [compact cylinder](docs/concepts/layered-cylinder-v1.png) and an [exploded stack](docs/concepts/layered-exploded-v1.png) with the active graph pulled out for reading. The current composed methodology supplies nine layers, including Decisions from the kernel.

See the [knowledge map concept](docs/concepts/knowledge-map-v1.png) for the general workspace, with an ER model expanded inside the Data region and a scenario providing focus across aspects. Its [generation prompt](docs/concepts/knowledge-map-v1.prompt.txt) records the intended layout and fictional example.

See the [coverage concept image](docs/concepts/coverage-hierarchy-v1.png) for a specialized investigation with paired views, a synchronized matrix, and a shared inspector. Its [generation prompt](docs/concepts/coverage-hierarchy-v1.prompt.txt) records the fictional example and intended selection behavior.

The reference implementation is the sibling project [spec-editor2](../spec-editor2/).

## Atlas plugin embedding

The standalone remains available. The open Atlas plugin now accepts host snapshots, compiles projections in Rust/WASM, supports host-backed editing, a shared search/voice field and live updates. Build/run commands, JSON Schema, API/data contracts, measured results and receiving-session migration instructions are in [docs/embedding/README.md](docs/embedding/README.md). Its two-port harness tests the production bundle with the exact host React/xyflow runtime, without starting or modifying Spec Editor.

The [native data layer handover](../../docs/core/README.md) covers the separate Rust
journal/model indexes and abi3 Python wheel for Spec Editor. Its integration
switch is off by default; source-project installation and rollout remain with
Spec Editor's receiving session.

Task 9 moved the standalone app and HTTP host into `standalone/` and made `npm run build` produce the embedded plugin. See [the exact copy map](docs/embedding/migration.md). The development root contains the [native integration handover](../../docs/core/integration.md).
