# 0001: Rust graph core and host, TypeScript browser interface

Accepted for the initial implementation, 17 October 2026.

## Decision

Use Rust for canonical graph contracts, native source access, indexing, aggregation, and future CPU-heavy projections. Use an Axum/Tokio local host and a bounded Rayon pool for parallel native work. Use TypeScript, React, Vite 7 with the SWC React plugin, and React Flow for the first browser canvas. Run Dagre layout in a bundled Web Worker.

Generate frontend wire-contract types from Rust using ts-rs. Preserve the existing Spec Editor files through a read-only adapter. Runtime startup needs Rust and Node during development; Python is not part of the application's execution path.

Keep native filesystem/source dependencies in `viz-source-spec-editor`, HTTP in `viz-host`, and portable contracts/algorithms in `viz-core`. This preserves a path for selected algorithms to compile to WebAssembly later. WASM is a future measured optimization; the current app does not ship a WASM module.

## Reasons

The user has encountered Python/GIL limits in Spec Editor and requested an alternative. Rust supports CPU-parallel graph work without Python's interpreter/GIL. [Rayon](https://github.com/rayon-rs/rayon) supplies data parallelism; [Tokio's guidance](https://docs.rs/tokio/latest/tokio/task/fn.spawn_blocking.html) distinguishes blocking work and CPU executors from async I/O. The first source capture executes off the async scheduler and parses files through Rayon.

The available notation/rendering ecosystem and existing frontend experience favor a browser interface. Rust alone does not remove costs in graph layout, DOM updates, labels, GPU drawing, or network transfer. Keep pan/zoom local and bound visible content. Preserve the [renderer experiments](../library-evaluation.md) before selecting a dense WebGL overview or investing in complete notation plugins.

[Axum](https://github.com/tokio-rs/axum) and [Vite](https://vite.dev/guide/) support a small local HTTP host and independent browser development. A later Tauri wrapper can package the browser interface and native core without replacing their contracts. Continue physical browser/tablet support; native packaging is not a prerequisite for this milestone.

## Initial stack

| Layer | Choice | State |
| --- | --- | --- |
| Native contracts and later graph algorithms | Rust, Serde | Implemented contracts. |
| Markdown adapter | Rust, serde_yaml_ng, SHA-256, WalkDir, Rayon | Read-only capture and additive kernel composition. |
| Local API/static host | Axum, Tokio, tower-http | Snapshot and on-demand element endpoints. |
| Shared wire types | ts-rs | Generated TypeScript committed with source. |
| Browser interface | TypeScript, React, Vite | Initial standalone workspace. |
| First canvas | React Flow | Generic ontology view, selection, navigation, bounded detail. |
| First layout | Dagre in a Web Worker | Background jobs with obsolete-result rejection. |
| Validation | Rust tests, Vitest, Playwright | Contract/navigation tests and real-project browser journeys. |
| Dense overview | MSAGL experiment | Planned. |
| Layered 3D | Three.js | Planned. |
| BPMN | Permissive component trial or shared SVG adapter | Planned. |
| Desktop packaging | Tauri | Deferred. |

Vite 8 pulls MPL-2.0 Lightning CSS as a mandatory dependency, so this implementation pins compatible Vite 7 and the SWC React plugin. Both lockfiles, including optional/development packages, must pass `npm run licenses`. Exact versions are recorded in the lockfiles and third-party inventory. This is a dependency-policy decision, not a rendering performance result.

## Consequences and limits

There are two implementation languages and a serialization boundary. Generated types reduce contract drift; metadata crosses that boundary once per capture and element bodies are fetched on demand. The host serializes the overview snapshot once, then reuses the response bytes.

The filesystem adapter ports a defined subset of Spec Editor's existing parser/composition behavior. Its source is attributed in `NOTICE`. Verify compatibility against the authoritative parser with real data. It reports parse diagnostics and preserves raw frontmatter, parallel records, role/confirmation metadata, and unresolved targets. Full ontology validation and operation references extracted from content remain later capabilities.

Capture uses deterministic content fingerprints and before/after file metadata checks. It is a working-tree capture rather than an atomic storage transaction. Live refresh, MCP/backend integration, compiled UML/BPMN semantics, physical touch verification, voice, and 3D remain tracked work in the implementation plan.
