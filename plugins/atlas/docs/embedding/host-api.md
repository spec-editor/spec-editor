# Host API

## Globals required before importing the plugin

The plugin bundle uses the host's React and React Flow runtimes. Set this exact
top-level shape **before** dynamically importing `atlas.js`:

```ts
import * as React from 'react';
import * as ReactDOM from 'react-dom';
import * as jsxRuntime from 'react/jsx-runtime';
import * as xyflow from '@xyflow/react';
import type {AtlasHostGlobals} from '../../src/plugin/shell';

const globals = {
  React, ReactDOM, jsxRuntime, xyflow,
  atlas: myAtlasHostApi,
  api: {registerView},
} satisfies AtlasHostGlobals;
window.__specEditor = globals;
const {default: registerAtlas} = await import('./atlas.js');
registerAtlas(globals);
```

The declaration is exported by [`src/plugin/shell.ts`](../../src/plugin/shell.ts)
and re-exported as a type by the plugin entry. Hosts should import the declaration
with `import type`, so type checking does not evaluate the plugin before globals
exist.

| Top-level key | Type / requirement |
| --- | --- |
| `React` | Full `typeof import('react')` module, shared with the host renderer. |
| `ReactDOM` | `typeof import('react-dom')`, including `createPortal` and `flushSync`. |
| `jsxRuntime` | `typeof import('react/jsx-runtime')`, including `jsx`, `jsxs`, and `Fragment`. |
| `xyflow` | Full `typeof import('@xyflow/react')` module **at this top level**. `ui.reactFlow` and an object containing only `Handle`/`Position` do not satisfy the contract. |
| `atlas?` | Optional `AtlasHostApi` from `src/embedding/host-api.ts`. A mounted graph needs this port; when absent, its view explains the missing port. |
| `api` | Required `{registerView(view): void}`. |

`registerView` receives one `AtlasView`. It is the only registration path: no
fallback to an older registration API is kept.

These are the complete view declarations, including the host compatibility props:

```ts
interface ViewComponentProps {
  selectedId: string | null;
  onSelect: (id: string) => void;
  setViewMode: (id: string) => void;
  window: string;
  setWindow?: (value: string) => void;
  overlays?: readonly DiagramOverlay[];
  chrome?: 'atlas' | 'host';
  toolbarContainer?: HTMLElement | null;
  rootId?: string;
  initialView?: {viewId?: string; representation?: Representation};
  representation?: Representation;
  onViewChange?: (state: {viewId: string | null; representation: Representation}) => void;
  theme?: 'light' | 'dark';
  onDiagnostics?: (stats: AtlasDiagnostics) => void;
}
interface AtlasView {
  id: string;
  label: string;
  tip: string;
  timeAxis: 'design';
  mediaAxis: 'image';
  ownInspector: boolean;
  component: React.ComponentType<ViewComponentProps>;
}
```

`selectedId`/`onSelect` synchronize host and canvas selection. `overlays` forwards
registered host overlays. `window` is the host time-window string; `setWindow`
and `setViewMode` are host navigation callbacks. The current design-time Atlas
view accepts those compatibility props without changing the host time window.
`DiagramOverlay` is exported by `src/embedding/overlays.tsx`.

### Initial view and controlled navigation (bundle 0.2.0)

`initialView` is read once per canvas mount. Its optional `viewId` is the ID of
a prepared view supplied by `AtlasHostApi.loadPrepared`, not a host tile ID.
For the Traces tile (`view=trace`), pass `{representation: 'traces'}` and include
the catalogue's prepared view ID when available. The Model tile (`view=atlas`)
omits the launch fields to open the default map.
Opening another prepared view or project requires a new component key.

The optional `representation` prop controls subsequent representation changes.
Without it, Atlas owns that state. `onViewChange({viewId, representation})` reports
the initial resolved state and internal switches; controlled switches request
the next value. Accept the request by updating the controlled prop and the host
tile/address together. Reuse the component when changing representations within
the same prepared view. An unavailable representation opens map, reports the
resolved state, and shows a dismissible explanation.

Every runtime shim validates globals before destructuring exports. A rejected
dynamic import names the missing or incomplete key, for example
`window.__specEditor.xyflow is missing: provide the full @xyflow/react module at
the top level`. The validator checks the exports the bundle consumes, including
`ReactFlow`, its provider, controls, hooks and edge components. Hosts should catch
the import rejection and present that message. The harness exercises missing
`xyflow`, `Handle`/`Position` alone, and missing `api` against the built bundle.

## Canvas and data ports

### Host-owned chrome (task 20)

Request `chrome: 'host'` in view props or `AtlasHostApi`. View props override static
API defaults; an explicit `toolbarContainer: null` suspends the toolbar. The same
options work on `KnowledgeCanvas`. Omitted chrome retains the existing standalone
header, branding, sidebar and footers.

Host mode renders neither application header nor aspect sidebar nor footer/status
line. The host tree selects canonical aspect/element ids through `selectedId`;
`null`, or the supplied `rootId`, returns to the complete project overview. Canvas
selection calls `onSelect(id)` and Back stays within Atlas, without URL changes.

Supply a mounted header slot with `toolbarContainer`. Atlas uses ReactDOM
`createPortal`, sharing the canvas state and host context providers. The portal
contains the omnibox, microphone, Run, Read summary, Conversation and inspector
toggle. It has no branding. The slot can change while mounted; React removes the
old portal automatically. Unmounting removes controls and cancels voice activity.
Keep host theme tokens on a common ancestor of both slot and canvas (usually the
document). Use reactive view props when the slot changes; changing a plain API
object property alone does not subscribe the view.

```tsx
const [toolbar, setToolbar] = useState<HTMLDivElement | null>(null);
return <>
  <header><HostControls/><div ref={setToolbar}/></header>
  <AtlasView {...viewProps} chrome="host" toolbarContainer={toolbar}
    rootId="project-root" onDiagnostics={setAtlasDiagnostics}/>
</>;
```

`onDiagnostics` receives captured revision/consistency, capture duration/workers,
layout duration/error, total/eligible/visible element counts, relationship count,
visible/total link bundles, unresolved targets and diagnostic count. Types are
exported as `AtlasDiagnostics` and `AtlasChromeOptions` by the plugin entry. Store
the latest value in the host inspector/Ops view; the callback has no persistence
side effects. Counts update with camera and model changes. Prefer a stable callback.

Host mode defines every internal palette override from these tokens, in either
theme. Literal color fallbacks apply only to self-contained Atlas. The build
adapter also covers nested CSS fallbacks, SVG strokes/fills and inline aspect
colors; it does not inject styles into the rest of the host page.

| Atlas use | Host tokens |
| --- | --- |
| Canvas and workspace | `--bg` |
| Panels, popups, controls, diagram cards | `--bg-panel` |
| Omnibox, form fields, secondary surfaces | `--bg-input` |
| Primary/secondary/muted/subdued text | `--text`, `--text-secondary`, `--text-muted`, `--text-dim` |
| Placeholder | `--text-tertiary` |
| Borders / light separators | `--border`, `--border-subtle` |
| Selection, aspect outlines, focus, microphone | `--accent` |
| Text on accent controls | `--on-accent` |
| Hover | `--header-btn-hover` |
| Lifecycle draft/reviewed/confirmed/blocked/deprecated/unknown | `--status-warn`, `--status-info`, `--status-ok`, `--status-fail`, `--text-muted`, `--text-muted` |
| Errors / validation | `--error` |
| Shadows / minimap masks | Transparent mixes of `--text-dim` / `--bg` |
| Font / code font / control corners | `--font`, `--font-mono`, `--radius-sm` |

`--surface-white`, `--success`, `--info` and `--radius` need no additional mapping:
their panel/status/small-radius counterparts above cover current controls. Host
mode uses exact lifecycle tokens without the standalone contrast adjustment.
External overlay colors remain host-supplied semantic data, as in the overlay
contract; choose host tokens in those descriptors too.

Browser acceptance runs over the frozen real model in both desktop and touch
projects. [Light preview](screenshots/host-chrome-light-plugin-desktop.png) and
[dark preview](screenshots/host-chrome-dark-plugin-desktop.png) use deliberately
different warm/purple host palettes, rather than Atlas defaults.

`KnowledgeCanvas` receives `{ source, selectedId?, onSelect?, theme?, features? }`. `selectedId` is a canonical element id or aspect id. Outside selection focuses it; canvas selection reports the id. Atlas Back uses an internal reducer and never changes URL or browser history. Pass `theme: "light" | "dark"`; host CSS variables `--se-atlas-font`, `--se-atlas-text`, `--se-atlas-background`, `--se-atlas-surface`, and `--se-atlas-border` override fallbacks. Give the container an explicit height; the canvas observes its own size.

The injected `KnowledgeSource` supplies snapshot, element detail, UML, BPMN, ER, prepared catalog, and prepared validation. The standalone adapter implements it with the existing native host. The browser adapter compiles all projections in WASM and supports editing through the host port.

The complete callback shapes are in `src/embedding/host-api.ts`. `createHostSource(host, core)` takes an `AtlasHostApi` and a browser core port. It compiles one consistent packet for all projection requests; loading does not call native HTTP endpoints. `applySnapshot(packet)` validates/compiles before replacing the active revision. `loadSnapshot` returns the lean HostSnapshot v2; `loadElement(id, signal?)` returns full ElementDetail on demand. Generated snapshot/patch schemas are linked in the embedding README.

Editing callbacks return **`WriteAcknowledgement = { basedOnRevision, patch }`**, never a whole snapshot. `basedOnRevision` equals the request's `expectedRevision`; `patch.schemaVersion` is 2, `sourcePath` identifies the same model, and `revision` is the new opaque authoritative revision. The host must check and commit revisions atomically in storage. Refusals reject with a human-readable error. Even a successful no-op advances revision and can return an empty change set.

`HostPatch` has optional `upsertedSummaries`, `upsertedProjections`, `removedElementIds`, `addedRelationships`, `removedRelationshipIds`, and `diagnostics` (complete replacement list). Empty change lists are omitted. Upserts replace a **whole entry** by id, including the whole projection/code-location entry; absent inputs clear prior values. Added relationship records also replace changed records with the same stable id. Removal always uses exact ids. `diagnostics: []` clears diagnostics; absent/null leaves them unchanged. Methodology, notation profile, aspect definitions, model identity and capture-metadata changes use a full snapshot event.

| Callback | Host return and changed data |
| --- | --- |
| `allocateId({aspect,elementType})` | Reserved id string, without changing the graph revision. The host resolves prefixes; creation retains this id. |
| `writeElement({intent:"create",expectedRevision,...})` | Acknowledgement containing the new summary and projection entry, changed owner/children summaries, and any created hierarchy/reference records. Full attributes/body stay in storage and `loadElement`. |
| `writeElement({intent:"update",expectedRevision,...})` | Only changed complete summaries/projection entries/records. A rename normally sends one summary; a non-projection attribute/body edit may send only a revision, triggering inspector detail refresh. Preserve unknown attributes/frontmatter/body/provenance and untouched code evidence. |
| `deleteElement({id,expectedRevision})` | Removed element ids (including authoritative cascade), exact removed relationship-record ids connected to the deleted elements, changed owner/children summaries and any records whose unresolved status changes. Do not leave loaded sources pointing to absent summaries. |
| `addRelationship({source,target,relationshipType,role,metadata,expectedRevision})` | New full canonical record with stable id and preserved role/metadata/source reference; also any related changed summaries/records. Preserve role-distinct parallel siblings. |
| `removeRelationship({recordId,expectedRevision})` | Exact removed record id, plus any related changes. Tuple-wide removal is insufficient when parallel siblings exist. |
| `loadPins({profile,scope})` | Pins object; presentation state has its own persistence. |
| `savePins(pins)` | Void on success, rejection on refusal; no model patch/revision. |

[patch.example.json](patch.example.json) shows a one-element rename; [patch.schema.json](patch.schema.json) is generated from Rust. Host write requests still contain complete form attributes obtained on demand, not just projection inputs. The host owns deletion policy, provenance and permission checks.

All editing callbacks are optional as a group (`host.editing`); when absent the canvas is read-only. The native standalone source remains read-only. No credential, arbitrary MCP tool runner or filesystem handle is exposed to browser code.

### Host view and representation navigation (task 23 addendum)

Trace Map is Atlas's `traces` representation of a prepared view. Atlas registers
one `atlas` view; the host's Trace Map tile mounts that same component with a
trace launch request. These options work on `ViewComponentProps`,
`AtlasHostApi` defaults and `KnowledgeCanvas`; view props take precedence.
`Representation`, `AtlasInitialView` and `AtlasViewState` are exported types.

```ts
type Representation = 'map' | 'coverage' | 'traces' | 'work' | 'priority' | 'gaps';
interface AtlasInitialView {viewId?: string; representation?: Representation}
interface AtlasViewState {viewId: string | null; representation: Representation}
```

`initialView` is read once per canvas mount. Its `viewId` identifies a
`PreparedView.id` in the catalog returned by `AtlasHostApi.loadPrepared(signal)`.
The host adapts the active methodology's Atlas views into that existing
`PreparedCatalog` contract (`fixtures[].validation.view`); the field name
`fixtures` is retained for compatibility and does not restrict hosts to demos.
Atlas validates the selected document against the active project and captured
revision before opening it. The plugin enables this host loader while keeping
the standalone demo/import UI hidden. No catalog is loaded without a view ID.

Omitting the initial representation opens `map`. Omitting the view ID opens the
project overview; Atlas does not guess a trace view. To open a different prepared
view later, remount with the new `initialView` (for example, key by project/view
ID). A later `selectedId` change still performs normal canonical navigation.
The starting default `selectedId: null` does not erase a prepared launch.

`map` is always available. `coverage` needs `view.coverage`, `traces` needs
`view.traces`, and `work`, `priority` and `gaps` need `view.work`. An unavailable
request opens that view in `map`, reports the resolved state through
`onViewChange`, and displays a dismissible status message naming the requested
representation. A missing, ambiguous, invalid or failed view load reports the
reason and keeps the project map usable. Aborted/unmounted loads cannot apply
a late view.

Without `representation`, Atlas owns the representation and calls
`onViewChange` after initial resolution and on each internal view/representation
switch: buttons, voice, map jumps, Atlas Back, and closing an investigation.
Selection, zoom, lens and scope changes do not produce duplicate view events.
`viewId` remains the prepared ID while exploring its map and becomes `null`
when the prepared view closes.

With `representation`, the host controls what is displayed, taking precedence
over `initialView.representation`. Internal switches call `onViewChange` with
the requested state; update the controlled prop to accept the request. A host
that retains the old value continues displaying it. Supported external prop
updates do not echo callbacks or add Atlas history entries. An unsupported
controlled value resolves to `map` and produces the same visible report and
resolved-state callback. This lets the host correct its tile/URL immediately.

```tsx
// The host owns routing and its methodology-to-catalog adapter.
atlasApi.loadPrepared = signal => loadMethodologyAtlasCatalog(signal);

function ModelView({viewId, route, setRoute}) {
  const representation = route.view === 'trace' ? 'traces' : 'map';
  return <RegisteredAtlasView {...viewProps} key={viewId ?? 'overview'}
    initialView={{viewId, representation}}
    representation={representation}
    onViewChange={state => setRoute({
      ...route,
      view: state.representation === 'traces' ? 'trace' : 'atlas',
      atlasViewId: state.viewId,
    })}/>;
}
```

Use the host router's location state for `route` so browser Back/Forward updates
the controlled prop. Apply the host's normal push/replace policy and avoid
adding an identical URL entry on initial resolution. Atlas never modifies the
browser URL itself. The harness verifies direct trace launch, callback order,
controlled acceptance/decline, browser Back/Forward, API defaults, fallback
reports, invalid catalogs and cancellation on unmount on desktop and touch.

## Editing behavior

The editable source is `createHostSource` with `host.editing` configured. Creation validates the selected region/parent and asks the host to allocate an id before writing. Connection choices follow effective aspect/type/global endpoint rules and knowledge-link cardinalities; data instance multiplicities remain separate. Forms use common and type attributes, required flags, allowed values and JSON/boolean/number controls. Native host authorization, provenance and validation remain authoritative.

Writes are serialized, applied optimistically before invoking the host, then reconciled with the acknowledged patch against a separately retained authoritative base. Temporary optimistic ids/records never enter the authoritative patch base. A rejection rolls back only while that authoritative base is still current; an intervening external revision is retained. Delete requires an explicit canvas confirmation. Removal sends an exact canonical record id, preserving parallel siblings. The callback must not implement this by the current pair-wide removal tool when siblings exist.

Dragging an element persists absolute atlas world coordinates through `savePins({profile:"atlas",scope:"project",positions})`. Children travel with a moved presentation container; unrelated tile geometry stays fixed. Pins change presentation only. Host persistence failures restore previous pins and display an error. The existing standalone adapter exposes no write capability.

## Shared input and speech providers

Atlas exposes one main search/commands/transcript field (`data-atlas-omnibox`). Its search and command labels refer to the same element. Push-to-talk is inside that field; recognized text and demo transcripts run through its command interpreter. Answers/follow-ups appear below it. Inspector connection filters and editing forms are separate contextual controls. No speech provider is required for typing or navigation; the microphone is disabled with a reason when unavailable. Speech output uses installed local voices only.

`host.speech.settings.provider` selects `none`, `browser-whisper`, `host-whisper`, or `cloud`. Host/cloud input calls the supplied `status` and `transcribe` functions; cloud credentials remain on the host and are not part of this contract. Native standalone input uses its existing local Whisper service. Host APIs should attach the user's authorization/provenance on write callbacks and keep cloud billing/provider settings outside the canvas.

Browser Whisper uses a dedicated module worker and a separately provisioned model/runtime. Configure `modelUrl`, the lowercase `modelSha256`, and `runtimeModuleUrl`. The model is checksum-verified and stored in Cache Storage by URL+hash; recordings are not cached. A runtime module exports `createWhisper({model: Uint8Array})`, resolving an object with `transcribe(pcmFloat32, language): Promise<string>`. Input is bounded to 30 seconds of 16 kHz mono WAV; worker termination cancels recognition. `speech/whisper/` provides the actual single-thread whisper.cpp bridge, without pthreads or SharedArrayBuffer, and `npm run build:browser-speech` builds its JS/WASM into `.local/browser-speech/`. Its wrapper fetches WASM bytes, so it also works with an octet-stream static route.

The optional browser speech build uses Emscripten 6.0.12 (`VIZ_EMSDK` may select an embedded installation) and the pinned whisper-rs-sys vendored whisper.cpp source (`VIZ_WHISPER_CPP` may select the same version elsewhere). The whisper.cpp runtime is MIT and the Atlas bridge is Apache-2.0; separately provisioned model weights retain their own license. The model is downloaded separately, not embedded in the plugin bundle.

## Supervised local speech service

Embedded Atlas uses `viz-speech` for local Whisper; it does not need a `viz-host` graph process. The crate exposes both the service binary and the shared speech library used by `viz-host`, preserving the standalone app's voice contract. The Spec Editor plugin supervisor owns starting/stopping the binary, provisioning its model, and proxying requests through the host backend. The page calls `HostSpeechPort`; it never requests the service's loopback port directly. The alternative cloud provider, user keys and its host proxy are owned by Spec Editor.

Build the binary with `cargo build --release -p viz-speech`. Supply a separately provisioned compatible model and its trusted SHA-256:

```sh
./target/release/viz-speech \
  --port 4318 \
  --model .local/models/ggml-base.bin \
  --model-sha256 60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe
```

That checksum identifies the multilingual base model pinned by `tools/setup-speech.mjs`. `npm run speech:setup` is an explicit optional provisioning step; the binary never downloads a model, runtime or other asset. Preserve the separately provisioned model's license notice. Relative model paths resolve against the process working directory; a supervisor should supply an absolute path.

| Argument | Environment | Default / requirement |
| --- | --- | --- |
| `--port <number>` | `VIZ_SPEECH_PORT` | `4318`; `0` requests an available ephemeral port. Always binds literal `127.0.0.1`. |
| `--model <path>` | `VIZ_WHISPER_MODEL` | Required for the service binary. |
| `--model-sha256 <hex>` | `VIZ_WHISPER_MODEL_SHA256` | Required for the service binary; the expected model SHA-256. |

Arguments override their corresponding environment values; `--help` lists usage. The service verifies the checksum and loads a CPU Whisper context before listening. Missing files, checksum mismatches, an unloadable model, invalid configuration or an occupied port fail startup with a clear error and nonzero exit status. There is no fallback download. `viz-host` retains lazy optional speech initialization: its default path is `.local/models/ggml-base.bin` with the pinned base checksum; setting `VIZ_WHISPER_MODEL` explicitly also requires `VIZ_WHISPER_MODEL_SHA256`.

Once listening, stdout contains one readiness JSON line, for example `{ "service": "viz-speech", "status": "ready", "url": "http://127.0.0.1:4318" }`. With `--port 0`, the supervisor reads the actual assigned port from `url`; it should not assume the default. Native diagnostics go to stderr.

| Endpoint | Contract |
| --- | --- |
| `GET /health` | Readiness/liveness JSON: `{ "status": "ok", "runtime": "rust", "service": "viz-speech" }`. Listening means model verification/loading succeeded. |
| `GET /api/speech/status` | Existing `SpeechStatus`: `{ "engine": "whisper.cpp · local CPU", "ready": true, "model": "ggml-base.bin", "maxSeconds": 30 }`. `model` is the model filename, not its full local path. |
| `POST /api/speech/transcribe?language=en` | Raw WAV request body (`Content-Type: audio/wav`); returns existing `SpeechTranscript`: `{ "transcript": "Show priorities.", "language": "en", "engine": "whisper.cpp · local CPU", "processingMs": 450.0 }`. `language=ru` is also supported. Timing/text here illustrate the shape, not a benchmark. |

For example, the host supervisor can probe `curl --fail http://127.0.0.1:4318/health` after starting its child. Each service holds one reusable model context and admits one recording at a time; a concurrent recording gets HTTP 429. Input must be mono 16 kHz, signed 16-bit PCM WAV, with duration 0.2–30 seconds and a maximum request body of 1,000,000 bytes. Decoding uses at most four CPU threads and a 25-second cooperative decoder deadline. Audio remains in memory and is neither persisted nor logged by the application. SIGTERM or SIGINT cancels active decoding and gracefully closes the service; the supervisor should await child exit before restarting it.

Errors return `{ "error": "human-readable message" }`. HTTP 422 covers unsupported languages, invalid/out-of-bounds or silent WAV, empty recognition and decoder cancellation/deadline; 413 rejects bodies above 1,000,000 bytes; 408 rejects a body that takes more than five seconds to arrive; 400 indicates an unreadable body. HTTP 503 indicates an unavailable model or a shutting-down service, and 500 indicates an internal worker failure. Keep these responses available to the host UI rather than presenting a blank transcript.

### Service checks and measured resources

After provisioning the model, run:

```sh
cargo build --release -p viz-speech
npm run test:speech:service
```

The wrapper starts its own release binaries on ephemeral ports, runs `tools/check-local-speech.mjs` against the new service, measures sampled resident memory, verifies idle and active-decoder SIGTERM exit, and checks that each owned port closes. It does not start Spec Editor or `viz-host`. On macOS it synthesizes “Show priorities”; on Linux supply a compatible WAV with `npm run test:speech:service -- /absolute/path/command.wav`. The wrapper accepts `VIZ_SPEECH_BINARY`, `VIZ_WHISPER_MODEL` and `VIZ_WHISPER_MODEL_SHA256` overrides. To check an already-running service, use `VIZ_URL=http://127.0.0.1:4318 npm run test:speech -- --service` (append a WAV path outside macOS).

The 2026-10-18 release run used the pinned multilingual base model on an Apple M1 Max (10 logical CPUs, 64 GiB RAM, macOS arm64). The first supervised process verified/loaded its model and reached readiness in **532 ms**; the second did so in **167 ms**. Recognition is measured after that preload:

| Observation | Server recognition | HTTP round trip |
| --- | --- | --- |
| First decoder request, “Show priorities” | 387 ms | 391 ms |
| Second request with the reusable context | 526 ms | 529 ms |

These two samples show ordinary run-to-run variation; they do not establish a warm-request speedup or a statistical latency guarantee. Service RSS was **155 MiB at readiness**, **197 MiB idle after the checks**, and **318 MiB at the largest 100 ms sample**, including model and decoder memory. The sampled maximum is an observation, not a memory cap or a guaranteed peak; another model or machine needs a new measurement. CPU decoding remains capped at four threads. Idle SIGTERM exited successfully in **9 ms**; SIGTERM during an admitted 30-second recording aborted recognition with HTTP 422 and exited successfully in **433 ms**, with both ports verified closed. See the recorded [recognition/bounds results](local-speech-metrics.json) and [service lifecycle/resource results](local-speech-service-metrics.json) for exact timings, binary/model hashes and sampling scope.

### Host proxy integration

Configure the browser-facing port with host-owned routes, for example:

```ts
const hostSpeech: HostSpeechPort = {
  settings: { provider: 'host-whisper', language: 'en' },
  async status(signal) {
    const response = await fetch('/api/atlas/speech/status', { signal });
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  },
  async transcribe(audio, language, signal) {
    const response = await fetch(
      `/api/atlas/speech/transcribe?language=${encodeURIComponent(language)}`,
      { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: audio, signal },
    );
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  },
};
```

`/api/atlas/speech/*` above is an integration example, not an endpoint implemented by this repository. The authenticated Spec Editor backend forwards those requests to its supervised child's fixed loopback origin, preserving the raw WAV, supported language, status codes and JSON contracts. Keep the chosen child port and model path on the host side. Forward the incoming request's cancellation signal to the upstream fetch and bound the proxy request body before forwarding it; aborting in the page must not leave the proxy waiting for a result the user discarded. Browser UI cancellation discards late results regardless of transport. The decoder deadline remains the bound if a disconnected HTTP request is not observed immediately by the native handler. The service exposes no browser CORS policy; it is reached by the host backend, not a cross-origin browser fetch.

## Applying patches and live snapshots

`HostKnowledgeSource.applyPatch(basedOnRevision, patch)` applies to the retained authoritative packet only when its revision matches `basedOnRevision`. It validates and compiles the complete candidate model before publishing once. On mismatch, it discards the delta and calls `host.loadSnapshot()` for a full recovery packet. Failed compilation/recovery keeps the last accepted model and shows an update error. There is no blind rebasing or lexical comparison of opaque revisions. Patch events are queued in delivery order.

`applySnapshot(packet)` also validates/compiles atomically and accepts the same `snapshot.sourcePath` model identity only; a different project requires a new source/component. For racing full snapshots the latest requested full snapshot wins. Host packets and patches are immutable, revision-consistent values.

`AtlasHostApi.subscribe(listener)` accepts either a lean **HostSnapshot** or **WriteAcknowledgement**. The source distinguishes the latter by its `patch` property. The subscription attaches while mounted and detaches on unmount. Deliver ordered authoritative external commits here; send a full packet after missed events or global methodology/profile changes. The bridge owns SSE ordering/reconciliation and can filter echoes of this canvas's own acknowledged writes. If it delivers a duplicate/obsolete delta, the base mismatch intentionally triggers full recovery. An external patch uses the same shape as a write acknowledgement, with the preceding committed revision as `basedOnRevision`.

Unchanged tiles retain coordinates and stable presentation groups even across bucket-size thresholds. New tiles use free space in their parent region. Removed tiles and canonical mappings disappear. Routes are recalculated once per update. No layout runs on zoom. Camera and selection remain; if the selected element was removed the inspector shows a tombstone until dismissed. Pins are applied after remembered unpinned geometry, so rejection restores the exact previous position.

The optional `reportMetrics` callback receives core WASM byte size, fetch/initialization/startup times, `executionMode` (`worker` or `main-thread`), latest compilation duration and an optional fallback reason. It is called after initialization and successful compilation. It exists for diagnostics/benchmarks; it does not change the model.

## Methodology profiles

`notationProfile: null` asks the core to resolve an exact bundled methodology-name match. Only `waterfall` auto-selects the bundled software profile; other names use `generic-v1`, even if their domain is `software`. A supplied JSON profile may declare `methodologyNames`; a mismatched binding falls back to generic. An empty binding means an explicitly supplied profile is applicable by host choice. `nodeKinds` maps `aspect.element_type` to UML metaclasses and optional custom stereotypes. Original summaries/records are retained in every case.

The authoritative bundled JSON is `crates/viz-core/profiles/software-waterfall-uml.json`; the root `profiles/` copy is retained for existing standalone consumers. Its `features.bpmn` and `features.er` enable the software-specific scenario/data projections. Custom UML profiles without those flags do not run these specialized compilers. These features currently expect the software profile's declared type/aspect names; another ontology needs its own projection adapter before enabling them. Unknown methodologies use `projections/generic.ts` with the same spatial atlas and semantic zoom, generic cards and directed typed links, without claiming UML semantics.

Speech settings are read when creating the source. Remount the view/source after a host provider or model-setting change. The host settings UI owns provider selection; the canvas does not expose cloud keys or billing controls.

Use absolute model/runtime URLs in speech settings (or construct them from the plugin entry URL in the host bridge); relative setting URLs resolve against the page. Core WASM resolves against the plugin entry itself. Projection compilation, prepared validation, trace and coverage calls run in a dedicated WASM module worker by default. The page-lifetime core is reused across view mounts. Host callbacks remain unchanged. Constructor/load/transport failure or a 30-second request timeout selects the main-thread core and retries the operation; semantic validation errors are reported without fallback. Atlas/trace layout workers are separate. Object cloning, patch assembly and React rendering still use the main thread, and each accepted patch currently recompiles the full lean model. See the worker and main-thread first-render samples in the embedding README.

## External diagram overlays (task 5)

Atlas accepts the existing Spec Editor `DiagramOverlay`, `DiagramOverlayProps`, `DiagramOverlayResult` and `OverlayVisual` shapes unchanged. Their structural declarations live in `src/embedding/overlays.tsx`; they match `packages/frontend/src/shell/types.ts`. No Cycle-specific transformation is needed. The host must forward its registered descriptors, in registration order, to the registered Atlas view:

```tsx
// In the receiving host's wrapper, inside its existing MCP/context providers:
const overlays = useRegisteredDiagramOverlays();
return <RegisteredAtlasView {...viewProps} overlays={overlays} />;
```

`ViewComponentProps.overlays` is the reactive hand-off; the plugin forwards it as `KnowledgeCanvas.features.overlays`. `AtlasHostApi.overlays` is an optional static fallback when view props do not supply a list. Updating that plain property alone is not a subscription. Use stable descriptors with unique ids and preserve registration order. Atlas uses one real React runner component per overlay, calls its hook unconditionally, and reports results through an effect exactly as the shell does. Overlay result objects/maps/nodes must be memoized as the shell's existing contract requires. Adding/removing descriptors does not change the parent component's hook order.

Hook props contain the entire canonical model, independent of camera/representation: `model.nodes` has every captured element id (including compartment fields), and `model.edges` has every relationship record's `id`, `source`, and `target`, including parallel and unresolved records. Spatial package/file/occurrence ids are not invented canonical nodes. Unresolved endpoint ids can be absent from nodes. `selectedId` is the selected canonical element or link anchor, otherwise null; `onSelect(id)` uses normal map navigation, scope guards and Back. Existing host context providers must remain above the Atlas view so Cycle hooks can use their own MCP/context dependencies.

`toolbar` outputs share one chrome row in registration order. `inspector` outputs appear above canonical inspector content for the selected element, including coverage selections. Visuals merge per field in registration order; later overlays win `ringColor`, and the same rule applies to other supplied fields. `sourceId` follows the shell's explicit variant/default tagging and is reflected in the generic `graph-node-card--<sourceId>` class.

Visible elements and fields carry their own decoration. Folded tiles aggregate canonical descendants once, including fields and multiple code occurrences: any child ring is retained, the latest registered ring provider wins, compatible numeric badges are summed, and the visible marker states how many descendants are marked. Tooltip details retain original ids/labels/badge descriptions. Nonmatching badge formats show the number of badges rather than inventing a numeric interpretation. Expanded frames do not collect offscreen descendants into misleading markers. Overlays do not modify layout, graph records, lifecycle status or analytical lens data.

## Built-in lifecycle status layer (task 5)

**Lifecycle status** toggles a built-in layer in both standalone and embedded Atlas. It starts off and persists through map navigation. The legend counts canonical elements in the active scope, including compartment fields, independently of zoom. Folded parents show a colour distribution and count, deduplicating repeated code occurrences. Revealed fields show their own status marker. Unknown lifecycle strings remain visible with a neutral colour; they are not converted to another state.

Colours resolve `--se-atlas-status-draft/reviewed/confirmed/blocked/deprecated`, then the host's `--status-warn`, `--status-info`, `--status-ok`, `--status-fail` or `--text-muted`, then light/dark fallbacks. Low-contrast tokens are adjusted toward black/white to reach 4.5:1 against the tile surface; this retains at least 3:1 with the 8% decorative tint. Text/counts accompany colour. Status stripes/distributions are separate from external overlay rings and supplied analytical lenses. Changes to host theme/style variables update the palette; toggling the layer and zooming never trigger layout. Controls remain in one horizontally scrollable row. Compact containers reduce decorative headers to preserve graph space; ER focus leaves clearance below notation controls so entity headers remain draggable.

## Host coverage in the open plugin (task 5)

Provide `AtlasHostApi.loadCoverage(aspect?, signal?)`, returning the existing `coverage_divergence` result extended with optional host-computed acceptance counts. The plugin exposes **Coverage scope** (whole project by default) and **Load coverage**, while keeping prepared/demo loading disabled. A missing callback appears as an unavailable capability; host errors remain visible and preserve the last accepted report.

```ts
interface CoverageDivergence {
  dead_paths?: Record<string, string[]>;
  confirmed_without_implements?: string[];
  dangling_implements?: string[];
  implements_share?: Record<string, [number, number]>;
  acceptance_counts?: Record<string, number>;
  error?: string;
}
// Host-owned transport; no URL or MCP tool is called by Atlas itself:
atlas.loadCoverage = async (aspect, signal) => {
  const [divergence, result] = await Promise.all([
    hostCoverageTransport({ aspect }, signal),
    hostElementAttributesTransport({ element_ids: capturedElementIds }, signal),
  ]);
  return {
    ...divergence,
    acceptance_counts: Object.fromEntries(
      Object.entries(result.attributes ?? {}).map(([id, attributes]) =>
        [id, Array.isArray(attributes.acceptance) ? attributes.acceptance.length : 0]),
    ),
  };
};
```

The example transport functions and capturedElementIds above belong to the host bridge; Atlas does not implement or invoke them. Request attributes for the same captured element set used by the matrix, as the existing CoverageMatrix does. Counts must be nonnegative safe integers.

A present map is loaded data: missing ids default to zero; an empty map gives zero in both acceptance columns. Omit the entire field when acceptance counts are unavailable; never substitute an empty map for a failed attributes request.

The host owns permissions, active-project routing, the delivery plugin, journal cache and consistency with its model stream. Return the tool result for that active project/aspect; propagate errors instead of substituting empty sections. Atlas never invokes the source coverage tool or starts a source service. Its adapter validates result shapes, preserves missing versus empty sections and uses the currently captured revision. Navigation changes, cancelled requests and revision changes prevent a late load from replacing the current investigation. A report from an older model revision becomes **Not loaded** until explicitly reloaded.

`src/embedding/coverage.ts` adapts the result into the existing `PreparedCoverage`/`PreparedView` contract plus a typed matrix sidecar. The prepared context contains all captured canonical elements and only relationships whose endpoints are captured; unresolved records remain unchanged in the canonical graph. The document is validated by the same Rust/WASM boundary. Map navigation retains project scope, shared canonical selection and Back. Exports include the raw divergence result, aspect and captured revision.

| Existing matrix column | What Atlas can show from this input |
| --- | --- |
| implemented | Exactly the Spec Editor report rule: **0** if the top-level requirement id is in the loaded `confirmed_without_implements` list, otherwise **1**. Child ids in that list do not change the root's cell. The indexer checks every supported marker form. An absent list is **Not loaded**. |
| tested | Number of elements in the requirement subtree with `acceptance_counts[id] > 0`; each element counts once, regardless of criterion count. Omitted counts: **Not loaded**. |
| acceptance passed | Number of tested subtree elements whose captured status is `confirmed`. Spec Editor defines confirmed as “implemented, tests passed”. Omitted counts: **Not loaded**. |
| open defects | Captured `violates` records from open `SRC-BUG-*` sources, using the existing settled-derived-element rule. |
| stale paths | Subtree element ids present as keys in `dead_paths` (including an empty path list, matching the report); absent section stays **Not loaded**. |
| sensors / alerts | Captured `measures` records from gauges/alerts to subtree leaves; parallel record ids remain individually counted. These are declarations, not runtime observations. |

Rows remain top-level `requirement` elements, optionally filtered by aspect, with 30 rows per page. Count cells disclose their source ids and exact counted relationship ids in the inspector. All four raw divergence sections remain available, including dangling ids and per-directory `[annotated files, total files]` counts, with 50 facts per page. Missing paths remain strings; dangling ids are explicitly unavailable rather than fake elements. Zero declared records is a neutral graph count. An implemented cell of zero means the indexer explicitly listed that top-level requirement without an implementation marker; its inspector retains that explanation. No source-to-code mapping or full-coverage claim is invented, and the matrix shows requirement/finding totals instead of a misleading zero-percent coverage score.

The hand-built fixture is `src/embedding/fixtures/coverage-divergence.json`; the harness uses `?overlays&coverage=full`, `coverage=no-acceptance` (the four divergence sections without counts), or `coverage=partial` (all host sections absent). These are synthetic inputs over the frozen real model, not results obtained by scanning the source project. See the [status light](screenshots/status-light.png), [status dark](screenshots/status-dark.png), [folded overlay](screenshots/overlay-folded.png), [field overlay](screenshots/overlay-detail.png), and [host coverage](screenshots/host-coverage.png) previews.

## Task 6 overview and navigation readiness

Overview navigation reserves a left rail for controls and top/bottom label margins. Aspect row gutters accommodate screen-sized relationship labels. Labels avoid package boxes and tabs, avoid one another and remain within the canvas; displaced labels have a leader to their original connector. Layout geometry is still computed once per capture, independently of zoom. Crowded detail labels can fold rather than overlap; exact records remain accessible through connections.

The canvas publishes `data-layout-state="ready"` when its atlas matches the captured revision, and `data-camera-state="ready"` after the final navigation scene commits. These are observability attributes for journeys, not a new host callback contract. Prepared/coverage tests wait for these states and assert summary disclosure is open before reading/downloading its context. Unit, standalone browser and plugin browser suites each have two concurrent workers; existing assertions and timeouts are unchanged.

### Neutral host content (task 21)

`chrome: 'host'` omits the overview hero, product eyebrow, empty-inspector logo
and slogan. The overview starts with the project graph. Optional `overviewTitle`
supplies a neutral heading; `emptyInspectorHint` overrides the plain selection
hint. Both accept text, with view props taking precedence over API defaults.
Aspect/element headings still describe the current selection. Standalone chrome
retains its hero and welcome identity.
