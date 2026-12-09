# Atlas embedding hand-over

Work stays in this repository. The Spec Editor owner session will move the history into `plugins/atlas` and shared core into `crates/viz-core`, expose the documented host API/runtime, and replace the old Trace Map/Graph Editor registrations atomically. No Spec Editor server, agent, parser initialization or mutation is run by these build steps.

## Core build

Install Rust's target with `rustup target add wasm32-unknown-unknown`. Use wasm-bindgen-cli **0.2.129**, matching Cargo.lock. Set `VIZ_WASM_BINDGEN` to its executable if it is not on PATH. `npm run build:wasm` builds the same viz-core crate used by the native host and generates `.local/wasm/viz_core.js`, its TypeScript declarations and `viz_core_bg.wasm`. The JS glue is bundled into core.worker.js and the entry’s main-thread fallback; the binary is copied beside that entry. The application fetches bytes and initializes with `WebAssembly.instantiate`; it does not require `application/wasm` or streaming instantiation.

For this machine the pinned official aarch64 Apple release archive was verified against upstream SHA-256 `81d4a23d56b3c3eb8187658329116d50e0b228a93b343825fb71f70179051cd1`. Upstream wasm-bindgen is MIT/Apache-2.0. The local CLI and generated binaries are ignored; normal Cargo installation of the pinned CLI is also supported.

`npm run schema` regenerates `snapshot.schema.json` and `patch.schema.json` from Rust. `npm run types` regenerates the TypeScript data contracts. `cargo run -q -p viz-source-spec-editor --example export_embedding -- ../spec-editor2 .local/embedding-real.details.json > .local/embedding-real.snapshot.json` makes a development-only read-only real-model capture. Embedded Atlas receives this format from the host and does not import the Markdown adapter.

`npm run test:wasm` compares native and WASM outputs on that capture, including every projection value and record, strict prepared validation, exact trace records and supplied coverage counts. [Recorded core measurements](wasm-metrics.json) explicitly name their environment (Node); browser/plugin measurements are recorded by the later harness.

## Integration contracts

- [Snapshot v2 schema](snapshot.schema.json) and [real-model excerpt](snapshot.example.json).
- [Incremental acknowledgement schema](patch.schema.json) and [rename example](patch.example.json).
- [Other data and per-view requirements](data-inventory.md).
- [Scenario branches, joins, routing and methodology rules](../bpmn-scenarios.md), with a [branch fixture preview](screenshots/bpmn-branches.png).
- [Host API](host-api.md); callback interfaces in `src/embedding/host-api.ts`.
- [Decisions needing host confirmation](questions.md).

The plugin, editing, shared input, live updates, methodology profile selection and built-module harness are implemented. Read [migration.md](migration.md) for the receiving-session sequence and [diagram-parity.md](diagram-parity.md) for coverage, including the optional state-machine deferral.

## Trace Map modes in Atlas (task 5)

The top-level atlas covers the aspect overview; the **Lifecycle status** layer supplies status colouring, distributions and canonical counts through semantic zoom. Registered external overlays use the existing shell DiagramOverlay contract, including ordered visual precedence, toolbar and inspector slots, and folded markers. The open plugin's **Load coverage** uses the host's coverage_divergence callback and retains all four raw sections plus the seven-column matrix. Task 6 applies Spec Editor’s report definitions: implemented is 0 for a listed top-level requirement and 1 otherwise; tested counts subtree elements with acceptance criteria, and acceptance passed counts confirmed elements among them. The host adds optional acceptance_counts outside the lean snapshot; omitting it keeps both acceptance columns **Not loaded**. Exact code mappings remain separate from these product counts. The receiving host moves the text report to its text view.

Forward the reactive overlay registry in view props and provide `loadCoverage` as documented in [host-api.md](host-api.md#external-diagram-overlays-task-5). [Data inventory](data-inventory.md#open-coverage-input-task-5) records exactly which conclusions the input supports. Tests use three Cycle-shaped hooks and a hand-built divergence fixture; no paid plugin or source coverage tool is executed. The production registry, context providers and transport remain the receiving session's integration work.

Previews: [status light](screenshots/status-light.png), [status dark](screenshots/status-dark.png), [folded markers](screenshots/overlay-folded.png), [field overlay/inspector](screenshots/overlay-detail.png), [host coverage](screenshots/host-coverage.png), [coverage without acceptance input](screenshots/host-coverage-no-acceptance.png), [touch overview](screenshots/overview-touch.png). [Capture evidence](trace-modes-preview.json) labels synthetic inputs and records actual counts. Reproduce with `node tools/capture-trace-modes.mjs` while the owned harness is running.

## Native speech service and optional browser recognition

`cargo build --release -p viz-speech` builds the separately supervised local speech service. `npm run test:speech:service` starts owned ephemeral-port services with the already provisioned model, checks the actual recognizer and its bounds, samples memory, and verifies idle/active SIGTERM exit. Embedded Atlas reaches it through the host proxy; no graph host or browser-to-service request is needed. The CLI/environment, readiness/health contracts and host proxy example are in [host-api.md](host-api.md#supervised-local-speech-service); defaults are in [questions.md](questions.md#local-speech-service-defaults-task-4).

The M1 Max release sample reached readiness in 532 ms and recognized the phrase in 387–526 ms after model preload. Observed RSS was 155 MiB ready, 197 MiB afterward, and 318 MiB at the largest 100 ms sample. [Recognition/bounds](local-speech-metrics.json) and [lifecycle/resources](local-speech-service-metrics.json) record the scope and exact results. `viz-host` mounts the same library and keeps standalone voice available with lazy optional model loading. Browser Whisper remains an optional provider.

`npm run build:browser-speech` builds the original Atlas bridge against the Cargo-pinned MIT whisper.cpp source. It needs Emscripten 6.0.12, activated with `--embedded` in `.local/emsdk` (or set `VIZ_EMSDK`). It emits `runtime.js`, `atlas-whisper.js`, `atlas-whisper.wasm` and the upstream license under `.local/browser-speech`; the plugin packager includes them when present. No model is bundled. Use a separately downloaded checksum-pinned GGML Whisper model in host speech settings.

`node tools/check-browser-whisper.mjs` verified actual browser WASM recognition of a local synthetic WAV saying “Open Data Entities”, with streaming disabled and `crossOriginIsolated: false`. [Measured result](browser-speech-metrics.json): about 0.8 s initialization and 28.9 s recognition with the multilingual base model, single-thread CPU. Browser recognition is functional but comparatively slow on that model; host Whisper or a smaller configured model is preferable when latency matters. This is an engine check; the plugin harness separately exercises the shared field and synthetic microphone path.

## Plugin build

`npm run build:plugin` builds WASM and a Vite library into `dist-plugin/`. The entry is `atlas.js` (default export `register(shell)`), styling is `atlas.css`, core is `viz_core_bg.wasm`, and worker/worklet modules are adjacent `.js` files. Optional speech runtime assets are under `speech/`; no model is packaged. `node tools/check-plugin-build.mjs` checks scoped CSS and separate WASM. The bundler also rejects inclusion of host React/ReactDOM/xyflow modules.

All React/JSX/xyflow imports resolve to `window.__specEditor` at module evaluation; no browser import map or duplicate framework is needed. The host must install the global before importing the entry and expose the **full** `xyflow` module (not only Handle/Position). Exact artifact sizes and measured browser timings are recorded below and in the harness metric files.

Worker construction uses a same-origin blob bootstrap that imports the cross-port module. The host must allow its plugin asset origin through CORS and allow blob workers in its CSP. Projection compilation runs in a separate WASM worker by default; atlas/trace layouts have independent workers. Both have main-thread fallbacks when workers are unavailable. WASM is fetched as bytes, so an octet-stream static route is supported.

`register` contributes id `atlas`, design/image axes, and its own inspector. The host supplies `api.registerView`; it is the only registration path and no fallback is kept. The receiving session owns atomic replacement of old Trace Map/Graph Editor registrations.

## Two-port built-plugin harness

Read-only capture: `cargo run -q -p viz-source-spec-editor --example export_embedding -- ../spec-editor2 .local/embedding-real.details.json > .local/embedding-real.snapshot.json`. Then `npm run build:plugin`, `npm run build:harness`, and `npm run dev:harness`. Open http://127.0.0.1:5401; plugin assets come from port 5402 with CORS and octet-stream WASM. Run `npm run test:plugin` against these servers. No Spec Editor server is started. The harness uses React 19.2.7 and xyflow 12.12.0 directly from the owner's frontend node_modules (read-only); writes, revision conflicts, rejections and pins stay in memory. The browser runs the production bundle, never a Vite source import. `?noWorkers&noSpeech` exercises all main-thread fallbacks and the disabled microphone. `?mainCore` disables only the projection worker, retaining layout workers for a fair compilation comparison; `?coreWorkerCrash` and `?coreRuntimeCrash` test asynchronous load/runtime failure.

Harness tests cover selection in both directions, zoom without relayout, internal Back, theme scoping, single input, synthetic microphone, ER fields/associations, BPMN tasks/sequence flows, optimistic editing and every write rejection, exact parallel-record removal, deletion confirmation and persisted drag pins. The synthetic recognizer isolates the microphone boundary; actual browser Whisper is checked separately above.

## Reproducible commands

Node >=22.12, Rust 1.94.1 (tested), wasm32-unknown-unknown and wasm-bindgen-cli 0.2.129 are required. Install npm dependencies in this repository with `npm ci`. On a fresh toolchain run `rustup target add wasm32-unknown-unknown` and `cargo install wasm-bindgen-cli --version 0.2.129 --locked`, or provide the verified pinned CLI through `VIZ_WASM_BINDGEN`. Browser speech is optional: build its runtime before building the plugin if it is to be packaged. It also needs CMake and the pinned Emscripten SDK described above.

```sh
npm run build:plugin
npm run build:harness
npm run dev:harness
# In a second terminal, same repository:
npm run test:plugin
```

The harness needs `.local/embedding-real.snapshot.json` and `.local/embedding-real.details.json`, exported together with the read-only command above, and the owner's frontend dependencies installed for its exact React runtime aliases. It never starts Spec Editor services. The receiving repository can adapt the harness aliases after migration; its page/plugin origins are intentionally separate.

```sh
npm run check
npm run test:rust
npm run test:wasm
npm run licenses -- --write
node tools/check-plugin-build.mjs
node tools/check-embedding-contract.mjs
npm run test:e2e
```

`npm run check` runs formatting, strict Clippy, TypeScript, standalone production build and browser unit tests. `test:e2e` preserves the existing standalone suite and starts only viz-host/Vite when necessary. `test:plugin` uses its own artifact directory, so both suites can run without corrupting Playwright traces. `npm run schema` regenerates per-view annotated Draft 2020-12 JSON Schema. Core fixtures/profile copies are checked for hand-over drift.

## Measurements and limits

The browser harness uses the full real capture (3,050 elements, 15,510 records), host React 19.2.7 and xyflow 12.12.0. Touch runs are Chromium tablet emulation (1180×820, touch enabled), not a physical tablet certification. Desktop viewport is 1500×1000. Metrics name their environment. First render measures view mount to the first aspect DOM appearance; the harness preloads its JSON file before mounting. It includes the host snapshot callback, WASM projection compilation and first atlas layout, and excludes the initial JSON file fetch and the separately recorded module import. Speech model initialization/recognition is measured separately. Sizes are uncompressed; the entry is about 131 KB gzip. Optional runtime assets contain no model weights.

[Desktop measurements](plugin-desktop-metrics.json), [touch measurements](plugin-touch-metrics.json), [native/WASM equality and timings](wasm-metrics.json), [browser speech engine measurement](browser-speech-metrics.json), and [verification record](verification.md).

The host integration remains the receiving Spec Editor session's work: full runtime exposure, authoritative lean snapshot/incremental write bridge, additive registration and atomic replacement of the old views. The memory harness verifies Atlas's behavior but does not verify the unconnected production bridge. In particular today's relationship tools need exact-record removal and role-distinct additions before replacement.

## Output inventory and follow-up measurements

| Artifact | Purpose | Bytes | gzip bytes |
| --- | --- | ---: | ---: |
| `atlas.js` | Default register(shell) ES module | 499,613 | 131,033 |
| `atlas.css` | Scoped light/dark styles | 69,377 | 12,947 |
| `viz_core_bg.wasm` | Shared Rust projection/validation core | 842,126 | 247,910 |
| `core.worker.js` | WASM compilation/query worker | 6,546 | 2,158 |
| `atlas.worker.js` | Stable atlas layout and ER routing | 210,103 | 56,494 |
| `layout.worker.js` | Existing trace layout | 66,453 | 19,093 |
| `whisper.worker.js` | Browser speech provider worker | 1,085 | 553 |
| `pcm.worklet.js` | Microphone PCM capture | 332 | 234 |

`manifest.json` names the entry and stylesheet. Optional `speech/` contains the whisper.cpp runtime JS/WASM and its license; model weights and synthetic recordings are excluded.

The frozen model has 3,050 elements and 15,510 relationship records. Lean v2 is **6.95 MB raw / 754 KB gzip**, below the 8 MB target, versus compact v1 at 21.73 MB / 2.75 MB. Relationship records remain ~83.5% of the payload. A representative rename acknowledgement with 64-character revisions is **571 bytes / 375 gzip**. Full details are fetched only on demand. See [snapshot sizes](snapshot-metrics.json), [patch sizes](patch-metrics.json) and [data inventory](data-inventory.md).

| Chromium environment | Projection execution | Compilation | First atlas render | Largest sampled main-thread interval |
| --- | --- | ---: | ---: | ---: |
| [Desktop](plugin-desktop-metrics.json) | worker | 134.7 ms | 1.122 s | 62.7 ms |
| [Desktop](plugin-desktop-main-thread-metrics.json) | main-thread | 122.4 ms | 1.007 s | 168.5 ms |
| [Touch emulation](plugin-touch-metrics.json) | worker | 128.9 ms | 0.956 s | 70.6 ms |
| [Touch emulation](plugin-touch-main-thread-metrics.json) | main-thread | 120.3 ms | 0.928 s | 187.4 ms |

Full-model native/WASM parity on Node v24.14.0: initialization 17.5 ms, compilation **170.7 ms** (previous v1 sample: 2148.6 ms). Browser runs used Chromium on Apple M1 Max/macOS arm64, desktop 1500×1000 and touch-emulated 1180×820 at device scale 2. Exact versions, machine, source revision and timings are recorded in each JSON file. These are isolated samples, not statistical benchmarks or physical-tablet results.

Worker startup/object transport adds overhead. Compare the sampled first-render and main-thread intervals above; each mode is a single observation, so their ordering is not a statistical result. A 16 ms timer records the largest observed interval during first render; this is a coarse event-loop measurement including callback cloning and rendering, not a pure WASM stall metric. Each patch still compiles the full lean model.

`node tools/measure-plugin.mjs` repeats all four browser modes in new contexts without concurrent test suites and refreshes the [ER/light](screenshots/er-light.png) and [BPMN/dark](screenshots/bpmn-dark.png) screenshots. `node tools/measure-snapshot.mjs` and `node tools/measure-patch.mjs` regenerate size reports; the optional ignored frozen v1 capture supplies the baseline only.

Native/WASM parity also covers the portable five-task branch/join fixture (seven source records), and the built-plugin suite exercises authoring under many-to-many plus legacy refusals. `node tools/capture-bpmn-branches.mjs` regenerates the synthetic branch preview and the real standalone DSC-029 image. See the latest acceptance section in [verification.md](verification.md).
