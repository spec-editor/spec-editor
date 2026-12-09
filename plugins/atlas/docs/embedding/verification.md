# Verification record

The task is implemented only in `spec-editor-viz`; the production `spec-editor2` repository is read-only. Its frontend dependencies are reused by the local harness; no production service is started.

Step 1: scoped/injectable canvas; 8 standalone desktop/touch navigation checks and `npm run check` passed.
Step 2: Rust/schema/adapter tests passed (26 tests); generated JSON Schema validated with the source environment's jsonschema, read-only with Python `-B`.
Step 3: full real capture native/WASM equality for UML/BPMN/ER, prepared validation, traces and supplied coverage computations; see wasm-metrics.json.
Step 4: methodology-driven writes, rollback, pins, ER and BPMN controls; browser units passed (40 tests at this step). Operations are exercised against a built plugin in step 7.
Step 5: 16 standalone navigation/voice checks passed; actual local browser Whisper recognized the synthetic phrase without streaming or cross-origin isolation. See browser-speech-metrics.json.
Step 6: plugin artifact audit passed: scoped CSS, separate WASM, no bundled host React/xyflow, no bare runtime imports. Permissive license audit passed with all Cargo features (181 npm, 125 external Cargo packages).

Final comprehensive verification and methodology/live-update results are recorded at completion below.
Step 7: 20 built-plugin desktop/touch journeys passed, including every write operation, refusal rollback and microphone input; real host frameworks and cross-port blob workers verified.
Step 8: three source/geometry regression tests passed, plus 8 built-plugin checks for ER creation, BPMN creation, pin persistence/rollback and external writes. External update checks assert unchanged world coordinates, camera transform and selection through edit/insert/delete, and visible rejection of another model.
Step 9: exact-name built-in and supplied-profile Rust checks passed; generic fallback browser journeys passed in both viewports. Native/WASM parity was rerun on the full frozen 3,050-element/15,510-record capture after the profile changes. Portable fixture/profile copies agree with the hand-over.
Step 10: graph/flow/class/ER/mindmap coverage documented against the real effective methodology and host diagram registry; optional state machines deferred with explicit ontology evidence in diagram-parity.md. Responsive embedding checks additionally cover 720×500 and 500×500 containers, without relayout, and prevent unsaved dragging of non-element regions.

Additional final regressions: voice navigation now commits before generating replies; the contextual follow-up journey passed ten repeated desktop/tablet runs. New-element autofocus carries a navigation version, so a delayed layout cannot override a newer canvas/search choice. The BPMN authoring case deliberately delays atlas workers and checks the connection source before creating the flow. Process frames retain their coordinate system when task/flow edits change Dagre's preferred dimensions. Camera navigation waits for geometry from the displayed snapshot revision. Existing trace workspaces also have cross-port workers and a tested main-thread fallback.


## Initial preparation acceptance, 2026-10-18

- `npm run check`: passed formatting, strict Clippy, TypeScript, standalone production build and **44 browser unit tests**.
- `npm run test:rust`: **28 tests passed** (22 core, 1 host, 5 source adapter); doc tests passed.
- `npm run test:e2e`: **80 passed, 2 skipped** against the latest Rust host and a read-only capture of the real model. Both skipped entries are desktop variants of touch-only gestures; tablet counterparts passed. This includes the added blocked-worker trace regression.
- `npm run test:plugin`: **26 passed**, production bundle, real host React 19.2.7/xyflow 12.12.0, desktop and tablet emulation. Includes delayed-worker BPMN creation/navigation, all optimistic writes/rejections, pins, exact parallel record removal, live external writes, generic fallback, shared synthetic microphone input and container resizing.
- Voice navigation stress regression: **10 repeated journeys passed**. Delayed-worker BPMN authoring regression: **6 repeated journeys passed**.
- After the final scoped dark-color correction, both built-module boot/theme journeys passed again, including minimum **4.5:1 contrast** for the inspector heading and active aspect. Screenshots were inspected from the final build.
- `npm run test:wasm`: full frozen real snapshot, every native/WASM projection value and strict validation/trace/supplied-coverage result match.
- Generated Draft 2020-12 schema and both the excerpt and full harness packet validated with jsonschema in read-only Python `-B` mode. Per-view annotations and portable profile/fixture copies agree (`node tools/check-embedding-contract.mjs`).
- `node tools/check-plugin-build.mjs`: passed; separate WASM/workers, scoped CSS, no host framework copy, no bare framework import or duplicate inlined core binary.
- Permissive-license audit: **181 npm, 125 external Cargo (all features) and 3 installed host runtimes**, all passed; inventory updated.
- Actual optional browser Whisper recognized the separately synthesized phrase without streaming or cross-origin isolation; see browser-speech-metrics.json. Microphone/hardware, physical-tablet and unconnected production-host adapter acceptance remain receiving-session checks, not claims established by emulation.

The first simultaneous test run revealed that the old two Playwright configurations shared artifact directories; those runs were discarded, the directories were separated and both full suites rerun. Final tests use fresh visualization host code. No Spec Editor server, initialization, agent, MCP mutation, source-file write or remote push was performed.

Controlled-node ports/dimensions are now supplied from atlas geometry, avoiding dropped links when xyflow refreshes its internal measurements. The final dark-theme review corrected surface/foreground token handling, inspected updated screenshots and verified heading/active-aspect text contrast.


## Follow-up acceptance: lean transport and worker compilation, 2026-10-18

All five follow-up steps are implemented in separate local commits, with defaults recorded in questions.md. The production source repository remains read-only; only visualization and in-memory harness services ran. No remote push was performed.

- Lean HostSnapshot v2 stores summaries once and only explicit projection inputs/code evidence. Full details are fetched on demand. A frozen real v1 capture was compiled before changes; every projection/query output matched v2. After compact serialization, the same comparison matched after restoring omitted default relationship fields. Stable/parallel ids and present source references/metadata are retained.
- Final full-model payload: **6,952,637 raw / 753,812 gzip bytes**, below 8,000,000 raw. Compact v1 baseline: 21,728,213 / 2,752,038. Relationships remain ~83.5% of v2. A representative rename acknowledgement with 64-character revisions is **571 raw / 375 gzip bytes**. Measurement scripts record source revision/environment/timestamp and regenerate the reports.
- Incremental writes replace complete changed entries by stable ids and apply against a separate authoritative base. Ordered external patches, exact record removal, temporary optimistic-id cleanup, atomic compile rejection, stale-base full recovery and rollback preserving newer external writes are covered. Unknown full attributes/frontmatter/body remain available to forms; the harness may add authoritative provenance.
- WASM compilation/query operations run in core.worker.js. Cross-port module import uses the existing same-origin blob bootstrap. Constructor failure, asynchronous load failure and runtime transport failure recover through main-thread WASM; semantic validation errors reject without fallback. A unit regression keeps initial startup metrics stable after later fallback.
- `npm run check`: passed formatting, strict Clippy, TypeScript, standalone production build and **51 browser unit tests**. The final metrics-only correction was followed by all 51 units and TypeScript again; schema-export annotations passed formatting and strict example Clippy.
- `npm run test:rust`: **30 passed** (24 core, 1 host, 5 adapter); doc tests passed.
- `npm run test:wasm`: all native/WASM projections, validation, trace and supplied coverage outputs match on the frozen **3,050-element / 15,510-record** capture. Final isolated Node v24.14.0/M1 Max sample: initialization 11.9 ms, compilation **143.5 ms** (previous full-v1 sample 2148.6 ms).
- `npm run test:plugin`: **34 passed** using the production bundle, exact host frameworks, desktop and touch emulation. All previous editing journeys remain green. After the final metrics correction and explicit lazy-detail preservation assertions, **8 targeted worker/boot/incremental journeys** passed again on both viewports.
- `npm run test:e2e`: **80 passed, 2 intentional desktop touch-gesture skips**, using the freshly rebuilt visualization host and real project data. Tablet counterparts passed.
- Draft 2020-12 snapshot and acknowledgement schemas validate themselves and the real excerpt/full snapshot/rename example using read-only Python `-B` and jsonschema. Portable fixtures and generated contracts agree. Schema v1 host packets are not supported.
- Artifact audit passed: scoped CSS; separate WASM and adjacent core/layout/speech workers; no duplicated host frameworks, bare framework imports or inline binary. License audit passed: **181 npm, 125 external Cargo (all features), 3 installed host runtimes**.
- Final isolated browser samples (Chromium/M1 Max/macOS arm64): worker first render **1.027 s desktop / 0.938 s touch**, main-thread compilation **0.953 s / 0.848 s**. Largest sampled timer interval was **63.7 / 64.6 ms** with worker compilation versus **192.4 / 172.2 ms** with compilation on the main thread. Exact environment/source/time definitions are in README and metric JSONs. The worker trades transport/startup overhead for responsiveness; these are individual samples, not physical-tablet or statistical certification.

The final ER light/BPMN dark screenshots retain the existing diagrams and were reviewed. Actual browser Whisper recognition was established in the initial preparation; its engine/runtime is unchanged here, and voice/typing/microphone journeys passed again. Each patch still recompiles the full lean graph; cloning/React rendering remain on the main thread. The receiving production host must implement the v2 snapshot/detail/acknowledgement bridge and ordered subscriptions; the memory harness does not establish that unconnected integration.


## Task 3 acceptance: scenario branches and joins, 2026-10-18

The session's assigned work in the integration plan is task 3 (`viz-codex-task-3-2026-10-18.md`); A1–A8 production integration remains with the receiving session. Five local step commits cover projection, routing, cardinality regression tests, built-plugin/native-WASM tests and this hand-over. `spec-editor2` remained read-only and its services were not started/stopped.

- Every declared same-process `next_step` is retained as a sequence flow, including branches, joins and parallel records. Branch/join diagnostics and withholding were removed. Existing cross-process/unresolved endpoint, ownership and disconnected-membership diagnostics remain. No gateway semantics are inferred; only explicit string `metadata.bpmn.condition` adds condition text.
- Fresh alternatives occupy separate columns with their join below. Ordered ports, obstacle-aware orthogonal routing and a second congestion pass avoid task interiors and shared route segments in the regression fixture; loops and frame containment are checked. Parallel records share geometry while retaining ids. Live additions/pins preserve task/frame positions. Final visual review aligned single-path forward ports to remove unnecessary bends.
- Effective-methodology rules remain data-driven: many-to-many permits second outgoing and second incoming links; 1-to-1 refuses both; 1-to-many permits the branch and refuses the join, with explanations. No legacy methodology is silently overridden.
- `npm run check`: formatting, strict Clippy, TypeScript, production build and **59 browser unit tests** passed on the final code.
- `npm run test:rust`: **31 passed** (25 core, 1 host, 5 adapter), plus doc tests.
- `npm run test:wasm`: full frozen 3,050-element / 15,510-record model matches native Rust for all projections, prepared validation, trace and supplied coverage. The portable 6-element fixture additionally matches every projection/validation/trace output and retains **all 7 flow records** with no process diagnostics. It validates against the generated HostSnapshot v2 schema.
- `npm run test:plugin`: **42 passed** on the final bundle, desktop plus touch emulation, including every prior editing/refusal/live-update journey and **8 new branch/join/cardinality/alias/condition/navigation checks**. New flow tests check painted SVG path length and viewport intersection, so ordinary straight connectors with zero-width SVG geometry are verified correctly.
- `npm run test:e2e`: **80 passed, 2 intentional desktop touch-gesture skips**, on the freshly rebuilt standalone visualization host. After the final centered-port refinement, both desktop/tablet BPMN flow-inspection/navigation regressions passed again; the full final plugin suite and unit/type/build checks were repeated.
- Artifact isolation, portable contract checks and the permissive-license audit passed (181 npm, 125 external Cargo, 3 host runtimes). No dependency was added.
- The refreshed [branch/join preview](screenshots/bpmn-branches.png) is an explicitly synthetic in-memory scenario added to the frozen project, with [capture evidence](bpmn-branches-preview.json), seven record ids, five endpoint-pair connectors and **zero routing failures**. Existing real DSC-029 [dark](screenshots/bpmn-dark.png) and [standalone](../screenshots/bpmn-scenario.png) previews were refreshed. Images were visually reviewed.

Reproduce the new preview with `node tools/capture-bpmn-branches.mjs` while the visualization/harness services are running. Existing `node tools/measure-plugin.mjs` refreshes all four isolated worker/fallback measurement samples. Camera/selection/zoom never perform layout or routing. Complex nonplanar inputs can still require crossings; bounded routing failures retain visible fallback connectors rather than hiding declarations, and labels fold when space is insufficient.

## Task 4 acceptance: supervised native speech, 2026-10-18

Three local step commits extract the service, share it with the standalone host, and add tests/measurements/hand-over. `spec-editor2` remained read-only; its services were not started or stopped. Cloud recognition and production supervisor/proxy integration remain with the receiving Spec Editor session.

- `viz-speech` is a separate binary/library crate with loopback-only HTTP, configurable/ephemeral port, JSON readiness, health and the existing `SpeechStatus`/`SpeechTranscript` endpoints. Startup verifies the supplied SHA-256 and loads the CPU model before binding; missing/mismatched/unloadable models fail clearly without downloads. SIGTERM/SIGINT requests native decoder cancellation and graceful drain.
- `viz-host` mounts the same library/router, retaining optional lazy speech and its existing endpoint URLs. Both verify model integrity before decoding. Audio stays in memory; one admitted recording covers body reception and decoding, with 0.2–30 seconds of mono 16 kHz 16-bit PCM WAV, 1,000,000 bytes, four decoder threads maximum and a 25-second cooperative decoder deadline. Body reception additionally times out after five seconds.
- `npm run check`: formatting, strict Clippy, TypeScript, production build and **59 browser unit tests** passed. `npm run test:rust`: **49 passed** (25 core, 5 adapter, 7 speech unit/router and 12 speech process tests), plus doc tests. Process tests exercise missing inputs/files, invalid SHA/port, checksum-before-bind, CLI/environment precedence and unloadable files without a real model or download. Router/audio/callback tests cover contracts, format/size/duration boundaries, admission, cancellation, deadline and shutdown.
- `npm run test:wasm`: the full frozen 3,050-element / 15,510-record graph and the 6-element / 7-flow branch fixture still match native projections, validation, trace and supplied coverage. The speech dependency remains outside the WASM crate.
- `npm run test:plugin`: **42 passed**, using the final production bundle and exact host frameworks on desktop and touch emulation, including voice/typing, editing/refusal, branch/join/cardinality, live-patch and worker-fallback journeys.
- `npm run test:e2e`: **80 passed, 2 intentional desktop touch-gesture skips**, on the freshly rebuilt standalone visualization host and real project data. Touch counterparts and existing voice/cancellation journeys passed.
- The actual release binary passed `tools/check-local-speech.mjs` via `tools/check-speech-service.mjs`: synthesized “Show priorities” recognition, eleven audio/language/size rejection checks, concurrent HTTP 200/429, and a stalled chunked upload rejected with HTTP 408 at 5.004 seconds while another request got 429. The same real-model recognition/bounds/concurrency check passed against the refactored standalone `viz-host`.
- The lifecycle wrapper starts only its own ephemeral-loopback speech processes, samples RSS every 100 ms, checks health/no CORS and tests SIGTERM idle and during an admitted 30-second recording. Both exited with code 0 and closed their ports; active cancellation returned HTTP 422. First readiness was **532 ms**, phrase recognition **387–526 ms**, RSS **155 MiB ready / 197 MiB afterward / 318 MiB largest observed sample**, and idle/active SIGTERM **9 / 433 ms** on the M1 Max. These are observations with sampling overhead, not latency or peak-memory guarantees. [Recognition/bounds evidence](local-speech-metrics.json) and [lifecycle/resource evidence](local-speech-service-metrics.json) include environment, model/binary hashes and timing scope.
- Release service size was **3,128,096 bytes**, excluding separately provisioned model weights. Permissive licenses still pass for **181 npm, 125 external Cargo and 3 host-runtime packages**. Existing permissive dependencies were reused; there are no new external packages. Plugin artifact isolation and portable embedding contracts also pass.

Reproduce with `cargo build --release -p viz-speech` followed by `npm run test:speech:service`. Outside macOS supply a compatible WAV. See [host-api.md](host-api.md#supervised-local-speech-service) for arguments/environment, supervisor readiness/health, host-only proxy callbacks and resource measurements; [questions.md](questions.md#local-speech-service-defaults-task-4) records the defaults. Browser Whisper remains optional; local native Whisper and the owner's cloud provider are the selected primary choices.

## Task 5 acceptance: remaining Trace Map modes, 2026-10-18

Coverage column interpretations recorded in this historical task 5 run are superseded by task 6 below.

Local step commits add shell-compatible external overlays, lifecycle status colouring, conservative host coverage, harness regression journeys, a compact-layout correction and this hand-over. `spec-editor2` remained read-only. Its services and the cache-writing coverage tool were not run. The actual production registry/transport and relocation of the text report remain the receiving session's integration work.

- Overlay hooks run in isolated React runners with the unchanged shell contract. Props use every canonical element id (including fields) and exact relationship record ids, including parallel/unresolved records. Ordered field precedence, explicit source variants, one toolbar row and inspector slots are retained. Folded tiles deduplicate canonical membership, sum compatible badges, disclose marked descendants and retain original tooltip details. Revealed fields and generic/ER/UML tiles carry decorations without changing layout.
- Lifecycle status is an independent, initially disabled layer. Legend and folded distributions count canonical elements in scope once; revealed fields retain status markers and unknown strings remain neutral. Host CSS tokens are adapted to 4.5:1 against the tile surface, with tests proving at least 3:1 after the decorative tint in both themes. Zoom/status toggles do not rerun layout.
- `loadCoverage(aspect?, signal?)` enables the open plugin's coverage workspace. A hand-built four-section fixture supplies explicit missing-annotation/path findings and directory counts; captured typed records supply declared bug/gauge/alert counts with parallel ids preserved. Positive implementation bindings, criteria and passing acceptance evidence remain Not loaded. No file path, dangling reference, code mapping or full-coverage assertion is invented. The existing Rust/WASM prepared validator accepts the adapted context; unresolved records stay canonical, outside that resolved validation scope.
- Loading errors preserve prior data; changed revisions invalidate reports until reload, and late loads cannot override newer navigation. Matrix cells share canonical selection and inspector details, map jumps and Back. Whole-project navigation stays available independently of the row aspect filter. All raw sections and raw-data export remain accessible, with bounded matrix/fact pages.
- The new harness journeys use three Cycle-shaped fake hooks, including rings, badges, toolbar controls and an inspector action. They cover folded/revealed fields, precedence, dynamic registration, canonical model identity, both themes/contrast, generic methods, full/partial/aspect coverage, unavailable capability, failures, revision invalidation, late responses and Back on desktop and touch emulation. Paid plugin code/services are not executed.
- Existing compact-container, drag/pin and BPMN flow inspection assertions exposed the extra chrome's height cost and an ER toolbar hit-target overlap. Controls now use one horizontal row, compact headers preserve graph space, and ER focus reserves clearance below notation controls. The six original targeted checks passed without weakening assertions.
- `npm run check`: formatting, strict Clippy, TypeScript, production build and **70 browser unit tests** pass. `npm run test:rust`: **49 pass**, plus doc tests. `npm run test:wasm`: full 3,050-element / 15,510-record frozen graph and the six-element / seven-flow branch fixture still match native outputs for every projection, validation, trace and supplied coverage. Shared Rust contracts and HostSnapshot v2 are unchanged.
- `npm run test:plugin`: **56 pass** on the final bundle (42 existing plus 14 new desktop/touch journeys). `npm run test:e2e`: **80 pass, 2 existing desktop touch-only skips** after the compact-header/focus correction. Original tests and assertions are unchanged.
- The final isolated `npm run check` passed all 70 units in 1.58 seconds. An earlier concurrent build/browser run hit the unchanged five-second ER routing unit timeout under CPU contention; no assertion or timeout was relaxed.
- Four isolated final browser samples retain the frozen source revision and host frameworks: worker first render **1.064 s desktop / 1.016 s touch**, versus **1.028 s / 0.930 s** with main-thread compilation. Largest sampled timer gaps were **68.6 / 73.2 ms** with the worker versus **176.6 / 173.1 ms** without it. These are observations, not statistical or physical-device guarantees; README and metric JSONs record exact scope.
- Portable embedding contracts, scoped CSS/artifact isolation and permissive licenses pass: **181 npm, 125 external Cargo and 3 host runtime packages**. No dependency was added. The browser bundle keeps separate WASM/workers and reuses host frameworks.

The [light](screenshots/status-light.png)/[dark](screenshots/status-dark.png) status previews, [folded overlay](screenshots/overlay-folded.png), [field overlay](screenshots/overlay-detail.png), and [host coverage](screenshots/host-coverage.png) were captured from the production bundle and visually reviewed. [Capture evidence](trace-modes-preview.json) marks the overlays/divergence as synthetic over the frozen real model and records counts. Reproduce with `node tools/capture-trace-modes.mjs` while the owned harness runs. See [host-api.md](host-api.md#external-diagram-overlays-task-5), [data-inventory.md](data-inventory.md#open-coverage-input-task-5) and [questions.md](questions.md#trace-map-replacement-defaults-task-5) for integration, limits and defaults. Physical-device acceptance remains outstanding.

## Task 6 acceptance: report rules, overview fit and settled journeys, 2026-10-18

This supersedes task 5's conservative interpretation of the product matrix columns. Reference definitions were read directly from the confirmed WID-088 requirement, `coverageMatrixData.ts` and `docs/STATUSES.md` in the source repository. All implementation changes remain in `spec-editor-viz`; `spec-editor2` was read-only, its services were not started, and its coverage tool was not invoked.

- **Coverage:** implemented is 0 when the loaded indexer list names the top-level requirement, otherwise 1. Child findings do not change this root cell. Tested counts subtree elements with positive host acceptance counts; acceptance passed counts confirmed elements among them, following Spec Editor's lifecycle definition. Optional `acceptance_counts` travels with loadCoverage, outside HostSnapshot v2. Omission stays Not loaded; an empty map is loaded zero. Counts are validated as nonnegative safe integers. Stale paths counts subtree keys in dead_paths, matching the report even for an empty path list. Inspector explanations, exact parallel record ids, all four raw divergence sections, errors, cancellation, revision invalidation, map jumps and Back are retained.
- **Regression fixtures:** one unit fixture checks implemented, tested, acceptance passed and stale paths together, including reviewed children with criteria, multiple criteria counting as one element, and child-only missing-marker findings. Separate checks retain parallel sensor/defect identities and reject malformed acceptance maps. Built-plugin desktop/touch journeys check positive tested/passed values for a confirmed requirement and Not loaded when acceptance_counts is omitted.
- **Overview:** initial fits reserve the control rail and label margins. Wider row gutters and collision-aware label placement keep all 12 displayed relationship labels readable on the captured nine-aspect desktop/touch overview. Labels retain leaders to unchanged connectors when displaced, avoid package tabs/tiles and each other, and stay inside the viewport. Harness assertions check that no native tile count or Explore action intersects the controls, and no displayed relationship label intersects a tile or leaves the canvas. With lifecycle status enabled, compact title/count spacing keeps the Explore action separate from the title, native count and lifecycle strip. The complete titles remain available in tooltips and the sidebar.
- **Settled journeys:** prepared/coverage journeys wait for the current atlas revision and final navigation scene, then assert the summary disclosure is open before reading its context. Camera completion commits the final semantic scene together with readiness. Unit and standalone browser pools use two workers, matching the existing plugin pool; assertions and timeouts, including the routing unit's five seconds, remain unchanged.

All five required commands were launched concurrently for the final implementation:

| Command | Result |
| --- | --- |
| `npm run check` | Formatting, strict Clippy, TypeScript, production build and **72 unit tests pass**; the unit suite completed in **4.13 s** while browser suites were running. |
| `npm run test:rust` | **49 pass**, plus doc tests. |
| `npm run test:wasm` | Every native/WASM projection, validation, trace and supplied coverage output matches on the frozen **3,050-element / 15,510-record** graph and the six-element / seven-flow branch fixture. |
| `npm run test:plugin` | **62 pass**, desktop and touch, **2.6 minutes**. |
| `npm run test:e2e` | **80 pass, 2 existing desktop-only skips**, **2.5 minutes**. Touch counterparts pass. |

Scoped CSS/separate-WASM artifact checks, portable contracts and the permissive license audit also pass (181 npm, 125 Cargo packages and three supplied host runtimes). HostSnapshot v2 and Rust contracts are unchanged. Browser metrics are refreshed separately after the concurrent run, using new contexts without competing suites; see the embedding README and metric JSON files for samples and their limits.

Refreshed production-bundle previews: [dark overview](screenshots/status-dark.png), [light overview](screenshots/status-light.png), [folded overlays](screenshots/overlay-folded.png), [field overlay](screenshots/overlay-detail.png), [touch overview](screenshots/overview-touch.png), [coverage with acceptance counts](screenshots/host-coverage.png), and [coverage without acceptance counts](screenshots/host-coverage-no-acceptance.png). These were visually reviewed. [Capture evidence](trace-modes-preview.json) marks the hand-built divergence/acceptance inputs as synthetic over the real frozen graph; it records implemented/tested/passed as 1 for REQ-001, implemented as 0 for REQ-002, and nine tiles/twelve relationship labels in the touch overview. Reproduce with `node tools/capture-trace-modes.mjs` against the owned harness. The receiving host must supply acceptance_counts to enable the two acceptance columns; physical-device acceptance and production bridge integration remain separate receiving-session work.

## Task 8 — public copy, command locales and configurable ports (2026-10-18)

All changes are committed in `spec-editor-viz`. `spec-editor2` was read-only; no Spec Editor service was started. The source-specific Task 7 adapters, parity helpers and call-site inventory now live under `crates/viz-source-spec-editor/integration/`, within an existing Atlas copy exclusion. The generic native crates and Python bridge remain public. The relocated runner passed all **21 signature comparisons** and **49 incremental checks**, with zero differences, against the isolated project copy.

The new audit parses the four patterns from the current sibling source script without executing that script. Its captured pattern set also works independently. It checks tracked and nonignored untracked files in the specified copy set, with only the requested locale exception to the Cyrillic rule. Neutral fixture names agree in both Rust/documentation snapshots and both prepared-view copies. Contract/schema/example agreement and the built-plugin asset check pass. Graph wording retains the meaning of relationships connected to an element.

```text
$ npm run check:public
Public-tree audit: 393 text files, 0 findings (current source patterns).

$ python3 tools/check-public-tree.py --source-audit .local/task8/no-source-audit.py
Public-tree audit: 393 text files, 0 findings (captured 2026-10-18 patterns).
```

English and Russian modules provide every command kind, number words, and contextual choice confirmations. Locale examples retain the earlier Russian phrases; tests import them from the modules. The parser uses the active recognition language and contains no language IDs or language-specific command patterns. Adding one locale module automatically registers it and populates the language selector. Built-plugin desktop/touch journeys verify Russian navigation, summaries, closing, localized follow-up choices and the host's explicit prepared-answer capability boundary.

| Command | Final result |
| --- | --- |
| `npm run check` | Zero audit findings; three Node tool checks, two Python audit checks, formatting, strict Clippy, TypeScript, production build and **75 unit tests pass**. |
| `npm run test:rust` | **59 pass**, plus doc tests. |
| `npm run test:wasm` | Native/WASM projections, validation, traces and supplied coverage match on the frozen **3,050-element / 15,510-record** model and branch/join fixture. |
| `npm run test:plugin` with the environment below | **64 pass**, desktop and touch, **2.8 minutes**. |
| `VIZ_WEB_PORT=5274 VIZ_BIND=127.0.0.1:4417 npm run test:e2e` | **80 pass**, **2 existing skips**, desktop and touch, **3.1 minutes**. |

The complete plugin suite used different ports and a separately named copy of the real frozen export:

```sh
VIZ_HARNESS_PORT=5541 VIZ_PLUGIN_PORT=5542 VIZ_WEB_PORT=5274 \
  VIZ_SNAPSHOT_PATH=.local/task8/capture.snapshot.json \
  VIZ_DETAILS_PATH=.local/task8/capture.details.json npm run test:plugin
```

The existing harness/static server held **5401/5402**, Vite held **5174**, and the existing standalone host held **4317** throughout. Listener records before and after the successful alternate-port run are byte-identical. The standalone suite also passed beside those servers using its separate **5274/4417** pair. Tool tests independently exercise runtime configuration, exact CORS origin and custom capture routes on dynamically allocated ports. Changing harness ports requires no bundle rebuild.

After the isolation checks, the owned default harness was refreshed. Four additional desktop/touch smoke journeys passed on **5401/5402**, covering cross-port loading and Russian commands. The normal harness URL remains available.

The receiving public-tree audit owns the planned allowance for locale text under `plugins/atlas/src/voice/locales/`. The local audit applies that agreed exception to `src/voice/locales/`; all other copied text remains covered. See [README environment variables](../../README.md#run-locally), [recorded defaults](questions.md#task-8-defaults), and [adding a language](../voice-interaction.md#add-a-command-language).

Raw run logs and port-listener evidence are in ignored `.local/task8-*.log` files. Task 6 performance samples are preserved; this run verifies behavior and isolation rather than publishing new timing samples.

## Task 9 — mirrored workspace and staged native validation

The plugin now lives at `plugins/atlas/` and uses the one shared root Cargo workspace. [Migration](migration.md) gives the exact copy locations and retirement of the old nested workspace. Shared crates remain at root; adapters and standalone code are outside both open copy sets. Cargo metadata locates shared crate and target paths, including a tested target-directory override.

The final audit reports **55 root-crate text files and 321 Atlas text files, zero findings in both sets**. `check` passes with four Node tool checks, two Python audit checks, strict Rust/frontend checks and 75 unit tests. Rust has 59 passing tests; WASM parity, contract/example agreement, plugin asset isolation and permissive licenses pass. The actual edition-2021 receiver passed 63 tests alongside the shared crates in a disposable combined workspace. Native packaging is crate-local.

Browser commands pass from this folder: 64 plugin journeys on 5541/5542, and 80 standalone journeys with two existing skips on 5274/4417. Four plugin and two standalone default-port smoke journeys also pass after refreshing the owned servers. Historical performance samples are preserved.

Core parity and measurements cover all component/stage configurations. **Broad-kind memory remains above the Python reference**, so stage 2 is conditional and stage 3 is cancelled. The full development checkout contains `docs/core/task9-validation.md`, machine-readable per-configuration results, and `docs/core/integration.md` with the per-stage deletion lists and checkpoint rollback contract. The receiving source and interpreter stayed read-only; no Spec Editor services were started.

## Task 10 — host dependencies and audits in copied trees (2026-10-18)

`VIZ_HOST_NODE_MODULES` selects the host dependency directory used by the harness aliases and license audit. Without an override, resolution tries the receiving tree before the sibling checkout. The existing frontend-directory override remains compatible. Tool tests cover both layouts, precedence, explicit overrides, invalid overrides, errors naming both default paths, and standalone configuration without the host dependencies. The harness production build passes in the normal sibling checkout, with an explicit override, and from a disposable receiving workspace using `packages/frontend/node_modules` without any override. No receiving-source edits or local config patches were needed.

The audit prints its listing method. At the Git work-tree root it retains tracked files and nonignored untracked files. Otherwise it walks the two copy sets, skips generated directories and applies root/nested `.gitignore` rules through an isolated temporary Git directory. This does not initialize or modify the copy. Tests cover both methods, a parent repository that ignores the copy, negated/nested ignore rules, generated directories, an injected audit finding, and failure on empty or binary-only inputs.

A complete copy of `plugins/atlas/` was placed at `.local/task10/other-repository/receiving/plugins/atlas/`, inside another initialized Git repository. That copy has no Git root of its own. Five generated directories containing deliberately failing text were added to verify their exclusion. Running the actual copied tool from its own Atlas directory produced:

```text
$ python3 tools/check-public-tree.py
Listing method: filesystem (.gitignore-aware).
crates/: 0 text files, 0 findings.
plugins/atlas/: 324 text files, 0 findings.
Public-tree audit: 324 text files, 0 findings (captured 2026-10-18 patterns).
```

The development checkout uses the Git listing method and reports **55 shared-crate text files plus 324 Atlas text files: 379 total, zero findings**. The separate copied-script regression first passes on clean content, then fails with one finding after a disallowed identifier is injected. An empty audit also exits unsuccessfully, so the zero-crate subtotal above cannot hide an entirely empty check.

| Command | Result |
| --- | --- |
| `npm run check` | Audit, **7 Node tool tests**, **6 Python audit tests**, formatting, strict Clippy, TypeScript, production build and **75 unit tests pass**. |
| `npm run test:rust` | **59 pass**, plus doc tests, on a serial rerun. |
| `npm run test:wasm` | All projections, validation, trace and supplied coverage match native Rust on the frozen **3,050-element / 15,510-record** model and the branch/join fixture. |
| `npm run test:plugin` on 5541/5542 | **64 pass**, desktop and touch. |
| `VIZ_WEB_PORT=5274 VIZ_BIND=127.0.0.1:4417 npm run test:e2e` | **80 pass, two existing skips**, desktop and touch, on a serial rerun. |
| Builds and auxiliary checks | Sibling/override/receiving harness builds, standalone production build, contract/example agreement, plugin asset isolation, and permissive licenses (**181 npm, 165 Cargo, three host runtimes**) pass. |

The initial concurrent run passed all Rust unit tests but failed during the Python extension's doc-test crate lookup; an unchanged serial rerun passed the full Rust command. The initial standalone run passed 79 journeys and failed the desktop Back/camera-return case (selection restored, camera coordinates differed); its preserved trace was inspected, and the full unchanged standalone suite passed when rerun alone. No assertions or timeouts were changed. These initial results and the final run logs are retained under ignored `.local/task10/`.

Historical performance JSONs are preserved; this task does not publish new timing claims. Work stayed in the development checkout and disposable copies. This task made no changes to `spec-editor2` or its interpreter and started no Spec Editor services.
