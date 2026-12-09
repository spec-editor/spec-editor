# Implementation plan: an adaptive, notation-aware knowledge canvas

Draft, 17 October 2026. This plan builds on [canvas interaction](canvas-interaction.md), [prepared views](prepared-views.md), and [layered views](layered-views.md). Library research and the experiments needed to make final choices are in [library evaluation](library-evaluation.md).

Implementation has started with the [Rust/TypeScript stack decision](decisions/0001-rust-typescript-stack.md). Current delivery and verification are tracked in [implementation status](implementation-status.md). The milestone gates below remain acceptance criteria; an initial implementation does not imply all gates have passed.

The first two increments deliver native Rust Markdown capture, the browser workspace, typed UML projection for the current software methodology, and continuous semantic zoom over a stable nested atlas. [Decision 0002](decisions/0002-stable-nested-atlas.md) records the initial atlas layout. This advances part of milestone 3 while renderer comparisons and physical-device gates remain open; it does not settle the final topology-layout engine.

The subsequent UX increment adds [complete connection navigation](connection-navigation.md) independent of viewport culling and a [declared code-file map](code-map.md) for Implementation. Incoming/outgoing types, cross-aspect destinations, canonical multi-file occurrences, and missing-file evidence are implemented. Full repository/symbol indexing, coverage analysis, and topology-aware layouts remain separate work.

The [scenario and runtime design](scenario-runtime-views.md) defines BPMN process detail, UML deployment detail for HOST environments, and a separate delivery-workflow view. The first [BPMN task/sequence-flow subset](bpmn-scenarios.md) is delivered with Rust projection, worker layout, and shared navigation. Rich BPMN semantics/interchange, a runtime representation registry, and HOST topology remain planned.

The [ER data-model increment](er-data-model.md) now adds a native revision-bound projection, selectable field compartments, explicit cardinality/role/navigability semantics, Crow’s Foot and UML presentations, topology/component packing, and bounded orthogonal routing within the continuous atlas. Missing data semantics remain unspecified; this advances data notation and local routing while a general notation registry, schema extraction, and broader layout acceptance remain separate work.

The investigation increments deliver the [prepared-view v1 boundary](prepared-view-contract.md): structural Rust validation, local examples, JSON import/export, explicit scope, independent lenses, supplied findings/evidence, producer-context export, and complete investigation history. This advances the foundation of milestone 6. The [coverage workspace](coverage-workspace.md) delivers paired hierarchies, a coordinated matrix, explicit coverage/freshness and metric definitions, evidence inspection, and shared selection/history. The [scenario investigation increment](scenario-investigations.md) delivers exact multihop trace walks, linked gap/WIP/priority views, blockers, and shared navigation/context. [Local voice interaction](voice-interaction.md) adds push-to-talk, typed commands, short summaries, and context-bound follow-ups through the same actions. Upstream analytics transport, durable sessions, and full code/symbol bindings remain outstanding.

## Direction and constraints

Build a standalone local web application, initially served by a local process and opened in a browser. It reads the existing Spec Editor knowledge graph; a desktop wrapper and IDE embedding can follow. Target thousands of elements and tens of thousands of relationships. Desktop and a physical touch laptop or tablet participate from the first milestone.

Use permissive open-source dependencies throughout. MIT, ISC, BSD, and Apache-2.0 are the initial code-license families to consider; verify the actual pinned packages and their transitive dependencies before adoption. Keep required notices. Third-party icons and fonts need their own checks. The current Spec Editor repository has an [Apache-2.0 license](../../spec-editor2/LICENSE), so attributed reuse of suitable code is an option.

The product is a continuous map of knowledge, with methodology aspects and scenario/capability perspectives over the same identities. Its distinctive behavior is adaptive detail, meaningful notation, and continuity while moving between representations. Coverage is one coordinated lens. Upstream analytics or an LLM supplies findings, rankings, coverage definitions, and semantic summaries; camera movement and rendering work locally without an LLM request.

Notation depends on the semantics of the current view. Software structures can use UML; business processes can use BPMN; data can use UML classes or an explicitly selected ER convention. A project overview and analytical matrices have their own visual conventions. Zoom changes detail within a representation. Changing from a class diagram to a process diagram is a deliberate contextual transition with retained selection and history.

## What exists in Spec Editor today

| Existing implementation | Architectural implication |
| --- | --- |
| [StorageAdapter](../../spec-editor2/src/storage/adapter.py) and [element models](../../spec-editor2/src/storage/models.py) expose elements, attributes, hierarchy, typed relationships, roles, provenance, and relationship confirmation/version metadata. | Put source access behind an adapter. Preserve the complete available records, independent of the storage backend. |
| [GraphIndex](../../spec-editor2/src/storage/graph_index.py) is a derived traversal index. Its node/edge projection is narrower than the element model and also derives operation-reference links from text. | Use it as an optional traversal capability. Import rich elements separately; identify extracted links as derived records. |
| The effective [methodology](../../spec-editor2/src/config/methodology.py) composes the project declarations with the kernel. The current software project has eight declared aspects and kernel Decisions. | Read the effective ontology, including all nine aspects. Raw project YAML alone is insufficient. |
| MCP [list/read/metadata tools](../../spec-editor2/src/agents/tools.py) already provide most required reads. `list_all_elements` omits attributes and content hashes; `element_attributes` provides batched hydration. | Load overview metadata first and attributes for the active view afterward. Do not request `fields="tree"` when building the relationship graph. |
| `get_methodology` returns useful composed types and visual hints, but omits top-level domain, common attributes, and some constraints. | Declare adapter capabilities. Add a read-only effective-schema export or explicitly versioned local supplement for missing information. |
| Existing frontend [profiles](../../spec-editor2/packages/frontend/src/graph/profile.ts) fold children into rows and support flow, lanes, ER, and UML-class hints. | Reuse mapping ideas and suitable glyphs. Introduce explicit notation semantics and validation around them. |
| The frontend [graph builder](../../spec-editor2/packages/frontend/src/graph/model.ts) deduplicates by source, target, and relationship type. | Build a richer canonical multigraph: that deduplication can merge distinct roles or record metadata. |
| Existing [layout abstraction](../../spec-editor2/packages/frontend/src/graph/layout.ts) uses Dagre on the main thread because of an IDE webview worker constraint. | Keep layout behind a port, but use bundled workers in the standalone app. Revisit host restrictions when embedding later. |
| `code_bindings` is available through the optional delivery plugin and returns its own code revision. | Treat code evidence as a capability. Missing plugin/index data means unavailable evidence, with a distinct state from a verified coverage gap. |

No new graph database is required for the first application. An indexed in-memory graph, cached snapshots, and workers are sufficient starting points. Reassess only against measured requirements.

## Architecture

```mermaid
flowchart TD
    S[Spec Editor storage and MCP] --> A[Source adapter and snapshot capture]
    A --> G[Canonical multigraph and effective ontology]
    P[Prepared findings and semantic mappings] --> C[Projection compiler and notation resolver]
    G --> C
    C --> D[Typed notation documents and source maps]
    D --> L[Worker layout and routing]
    L --> V[Cached geometry and multiscale projections]
    V --> R[2D notation, BPMN, and 3D layer adapters]
    N[Shared navigation, selection, history, and input intents] <--> R
    N --> I[Inspector, evidence, search, and narration]
```

### 1. Source adapter and canonical graph

Use one source port with a native read-only Markdown capture first, followed by captured-JSON and live MCP adapters. The Rust host serves the browser and source API; during development, the browser server proxies that API and serves the same app to a touch device on the configured local network. Portable graph contracts/algorithms remain separate from filesystem, HTTP, and IDE dependencies.

Start with `get_methodology` and paginated `list_all_elements`. Hydrate `element_attributes` for the chosen scope and `read_element` for full inspector/provenance needs. Use an explicit read whitelist; some tools with read-oriented names launch analysis and are inappropriate for ordinary navigation. Read optional code bindings when relevant rather than scanning code on every render.

The canonical graph retains element IDs, raw relationship type and role, owner and target, metadata, hierarchy declarations, provenance references, and unresolved targets. Distinguish raw facts, normalized semantic relationships, and extracted references. For example, a child-to-parent pointer may project as a parent-to-child containment connector; retain both the original record and the mapping rule. Reconcile reciprocal declarations for presentation without deleting their source records.

Report completeness per relationship family. Summary reads include explicit relationships and hierarchy/derivation/coverage references; operation references extracted from content require an indexed export or additional processing. A fast overview can open before that enrichment, with its limits recorded. Unread content is not evidence that such relationships are absent.

Relationships currently lack universal persistent UUIDs. Give each exported record an unambiguous revision-scoped reference, preserving duplicate records. Use producer IDs when available and reconcile stable identities across revisions where possible; endpoint/type tuples alone cannot identify parallel records. Synthetic groups and diagram occurrences have separate visual IDs and member references.

A snapshot records project identity, capture time, ontology/profile versions, completeness, and source fingerprints. A Git commit alone does not identify a working tree of edited Markdown files. Existing paginated MCP reads do not promise an atomic graph revision: a capture must check for changes and retry, or report a best-effort capture. A consistent snapshot export is the preferred extension. The server's running-code revision and the code-binding index revision are separate from the knowledge revision.

The native Markdown adapter reads the full declared schema and composes locally available kernel additions without journalling. Its compatibility needs verification against Spec Editor's own parser. For other storage backends, missing MCP effective-schema fields need a read-only schema export or explicit capability supplement. Additional notation mappings live in a versioned visualization-side profile and must not invent domain constraints.

### 2. Projection compiler and notation registry

Treat each notation as a typed projection, rather than a theme applied to generic nodes. The compiler performs:

1. Source-reference and ontology validation, retaining diagnostics for partial data.
2. Selection of view scope and presentation groups, separate from domain ownership.
3. Notation resolution using the view intent, explicit profiles, and supplied semantic structures.
4. Mapping into a typed UML, BPMN, ER, or generic document, with notation-specific validation.
5. Construction of source maps, hierarchy, aggregates, and layout constraints.

Use this resolution order: user-pinned representation; explicit view/aspect profile; compatible typed structures and view intent; an explainable suggestion; generic typed fallback. A suggestion can be accepted and saved. Do not switch notation repeatedly while the user pinches or pans.

The current methodology has `domain: software`, aspect `default_diagram`, and `visual.graph` hints. It does not define a domain/notation registry per aspect. The initial [software UML profile](../profiles/software-waterfall-uml.json) declares node mappings; Rust implements and checks their relationship/ownership rules. Future profiles should be associated with methodology identity and version through a registry. An upstream schema extension can make them portable. Labels such as `class` or `flowchart` are hints, rather than proof that the source contains the semantics of those standards.

| View intent | Candidate notation | Required semantics |
| --- | --- | --- |
| Software module structure | UML packages/components | Declared grouping/ownership and component meanings; explicit dependency mappings. |
| Data model | UML class or a named ER convention | Entities, fields, associations, and supplied cardinalities. Missing multiplicities stay unspecified. |
| Ordered software behavior | UML activity or sequence | Control flow for activity; participants and ordered messages for sequence. A relation graph alone is insufficient. |
| Business or software scenario workflow | BPMN 2.0 | Tasks/events, control flow, gateway semantics, process boundaries, and participants/messages when used. |
| Runtime placement and deployment | UML deployment | Environments/nodes, explicit deployed-artifact/service bindings, and supplied communication paths. |
| Cross-aspect trace | Typed graph, optionally UML dependencies where valid | Actual links, roles, direction, and evidence. An `implements` label alone does not imply UML realization. |
| Whole-project overview | Aspect/group aggregates | Membership, counts, source revision, and typed relationship bundles. |

Use [OMG UML 2.5.1](https://www.omg.org/spec/UML/2.5.1) and [OMG BPMN 2.0.2](https://www.omg.org/spec/BPMN/2.0.2) as reference specifications for implemented subsets. Publish which constructs each plugin supports. A generic association must not acquire a composition diamond, inheritance triangle, or BPMN message-flow marker through a styling guess.

The existing software scenarios do not automatically constitute business processes. A strong LLM may prepare a BPMN projection, but it must provide typed semantic data and provenance. Validate process membership and flow endpoints, gateway/event types, and supplied conditions. A sequence flow across pools is a diagnostic; a traceability link across aspects remains a trace overlay rather than becoming BPMN control flow. Structural validation cannot certify that an LLM's business interpretation is correct, so inferred mappings remain inspectable.

Each notation document has a common envelope—scope, source revision, profile version, diagnostics, and source map—and its own semantic payload. UML keeps classifiers, members, and relationships; BPMN keeps processes, participants, events, gateways, and flows. Renderer adapters translate these documents into their native models. Common render primitives may be generated afterward, without discarding the semantic document.

Every visible object maps to source records or explicitly synthetic presentation content. A field folded into a class compartment retains its element ID. A bundle retains its member links and count unit. Selecting either representation opens the same inspector. Multiple appearances of an element share a canonical selection without sharing a visual-instance ID.

For a concrete first projection, the current `data_entities` aspect declares `entity`, `field`, `consists_of`, and `references`. A profile can map an entity to a UML class, a confirmed entity-to-field membership to an attribute compartment, and an entity reference to an association. Preserve the field's `data_type`, `required`, and `unique` values and every member's source ID. The methodology's relationship cardinality constrains knowledge records; it does not automatically establish the multiplicity of runtime domain instances. Only an explicit semantic mapping or supplied domain multiplicity can put `0..*` or `1` on that association. This is why preprocessing needs typed semantic rules in addition to graph layout.

### 3. Layout and adaptive detail

Separate three timescales:

| Trigger | Work |
| --- | --- |
| Pan, pinch, or wheel movement | Camera transform, viewport culling, label visibility, and selection highlighting. |
| Crossing a readability threshold | Choose a cached detail projection, reveal compartments/children, or schedule missing detail. Use hysteresis to prevent flicker. |
| Expand/collapse, changed facts, a new profile, or explicit Arrange | Measure changed objects and run constrained layout/routing for the affected region in a worker. |

Define four initial detail levels: aspect aggregates; nested groups; readable elements and local edges; attributes/operations/content. Select levels using projected size and device readability, with an explicit Open action available at every scale. The surrounding map remains visible as context. Counts cover all members in scope, including hidden or unloaded members; label the distinction.

Dynamic placement should preserve landmarks. Seed new arrangements from cached positions, retain user pins, reserve group space, and prefer moving changed branches over the whole map. When expansion needs more space, reflow the affected neighborhood and animate a transition around the selected anchor. Reroute affected edges after geometry changes. General-purpose layout engines do not guarantee all these behaviors; the layout coordinator must enforce constraints and reject unsuitable results.

Cache geometry by snapshot, scope, profile, grouping version, measured sizes, and constraints. Layout jobs carry revision/job tokens; discard obsolete results. Where an engine cannot abort mid-computation, isolate or terminate its worker instead of blocking interaction. Avoid sending the entire graph through React state on each camera frame.

Grouping starts with declared containment and upstream prepared groups. Optional topology-based clusters are presentation groups with an explanation, and their identities should be reconciled across updates. An all-project overview represents the full loaded project through aggregation; it must not silently show only high-degree nodes.

Use notation-specific layout strategies: layered placement for dependencies, constrained placement for free compound graphs, temporal ordering for sequence diagrams, and BPMN-aware placement for pools/lanes/control flow. A single force layout cannot satisfy all these requirements.

### 4. Shared 2D and 3D projections

Each aspect has a local 2D coordinate system. The stacked/cylindrical view transforms these planes into 3D, using the same IDs and cached local geometry. Dynamic layer spacing and constrained ordering can reduce occlusion; cycles and links that skip layers remain intact. Preserve the user's chosen order and offer a reversible Arrange action rather than making the stack spin or reorder on every zoom.

The early 3D experiment should use aggregate shapes and selected relationship bundles. Pulling out a plane leads to a face-on 2D view for readable notation. Store the stack pose and 2D camera separately so Return restores the previous context. Dense HTML cards on every tilted plane are an experiment to avoid by bounding visible detail, not a requirement.

All renderers use shared selection, scope, lens, history, and intent dispatch. Only the active interaction surface handles a gesture. A BPMN viewer's native camera is connected through the host adapter; it does not establish an independent investigation/history. Geometry source maps connect projected hit targets back to canonical knowledge.

### 5. Interaction and prepared answers

Separate camera, location, selection, expanded groups, scope, lens, and return anchors as already described in [canvas interaction](canvas-interaction.md). Pointer, touch, keyboard, and voice dispatch the same intents, such as `select`, `openGroup`, `followLink`, `fit`, `return`, `setRepresentation`, and `requestPreparedView`.

Touch needs pinch around its center, predictable panning, visible Open/Back controls, and generous hit areas. The inspector provides relationship navigation without requiring precise taps on thin edges. Test gesture conflict with browser scrolling, inspector scrolling, and 3D orbit from the first milestone. Orbit is an explicit mode. Essential actions must also work without hover or double-tap.

Push to talk captures a request with the current context; a speech/intent provider returns an intent or a prepared answer. Short narration refers to the same selected IDs. Keep speech providers replaceable and check runtime/model licenses when selecting them. A recorded or mocked provider can exercise the complete interaction before deployment integration. Local navigation commands need no new semantic analysis; coverage/gap requests go to the upstream producer. Late responses cannot replace a newer investigation.

## Initial code skeleton

Use a Rust workspace and one TypeScript/React app. Rust owns canonical wire contracts, native source processing, and future heavy graph/projection algorithms. The browser owns immediate navigation, view state, and renderer integration. The existing frontend's React/React Flow experience reduces integration work. The following structure includes both implemented and planned modules; see implementation status for actual delivery:

```text
crates/
  viz-core/                   # portable contracts and typed UML compiler
  viz-source-spec-editor/     # native Markdown/schema reader and parallel capture
  viz-host/                   # Axum/Tokio API and static application host
src/
  generated/                  # TypeScript wire types generated from Rust
  contracts.ts                # browser navigation/layout contracts
  sources/                    # native API client, future snapshot/MCP adapters
  graph/                      # indexes, record identity, revision reconciliation
  atlas/                      # current nested geometry, visibility, UML scene adapter
  projections/                # notation registry, compilers, source maps, aggregates
    uml/
    bpmn/
    generic/
  layout/                     # engine ports, constraints, geometry cache, scheduler
  workers/                    # layout, routing, larger projection jobs
  navigation/                 # camera, history, scope, selection, common intents
  renderers/                  # host port plus the adapters selected by experiments
  interaction/                # pointer, touch, keyboard, speech-provider boundary
  ui/                         # shell, inspector, search, minimap, prepared answers
profiles/                     # versioned methodology-to-notation mappings
tools/                        # license audit and reference-parser compatibility
fixtures/                     # small contract cases and local snapshot manifests
benchmarks/                   # reproducible interaction/layout harness
docs/decisions/               # choices made from measured results
```

Define `KnowledgeSource`, `ProjectionCompiler`, `LayoutEngine`, and `RendererAdapter` ports. Source reads expose completeness, capability, and revision information. Compiler output exposes diagnostics and source maps. Layout takes typed constraints, measured sizes, previous geometry, and pins. A renderer exposes mount/update, camera conversion, hit testing, selection highlighting, and disposal. Semantic documents retain notation-specific types; the renderer port need not pretend that BPMN and UML have identical native APIs.

Use Axum/Tokio for the local API and isolate CPU-heavy native work in a bounded Rayon pool. Generate TypeScript wire types with ts-rs. Use Vite 7 with the SWC React plugin and React Flow for the current canvas; Vite 8's mandatory Lightning CSS dependency conflicts with the permissive-only policy. The active atlas uses a bundled nested-packing worker; the earlier Dagre worker remains for comparison. Browser rendering and immediate interaction remain independent of host request latency. Rust/WASM and Tauri packaging remain measured follow-ups rather than prerequisites.

## Incremental delivery

Each milestone ends in a usable demonstration and an explicit acceptance gate. Order is based on dependencies, rather than a calendar estimate before the renderer experiments.

| Milestone | Implement | Acceptance gate |
| --- | --- | --- |
| 0 — Architecture skeleton | App shell, contracts, source/renderer/layout ports, navigation state, a small snapshot, and pointer/touch controls. Define license policy and benchmark recording. | Select, pan, pinch, Open, and Back work on desktop and a physical touch device. Scope stays unchanged. A renderer can be replaced without changing canonical IDs. |
| 1 — Existing graph end to end | Read-only snapshot and MCP sources, composed ontology, multigraph, lazy attributes, source references, completeness diagnostics, and a basic aspect overview. | Open the real Spec Editor project on both device classes. Inspect parallel roles, unresolved targets, and the ninth kernel aspect. Source files remain unchanged. Capture initial loading/gesture measurements. |
| 2 — Renderer and layout decisions | Compare React Flow detail with MSAGL's large-map approach; compare Dagre/MSAGL layouts on identical projections. Add a thin Three.js stack and a small BPMN viewer test. | Record device/browser, exact library versions, dataset fingerprints, frame times, selection latency, layout duration, label readability, and displacement. Verify dependency licenses and published APIs. Write decision records; keep only the engines that earn their place. |
| 3 — First complete notation-aware journey | UML structural/data projection over real software elements, source maps for folded fields, four detail levels, search/reveal, minimap, history, and selected-link following. | Overview → aspect → group → element → another aspect → Back preserves meaning, selection, and anchors. No invented multiplicities or inheritance. Bounded visible detail remains readable on touch. |
| 4 — Adaptive layered map | Production 3D layer projection, controllable spacing, focus/pull-out, selected cross-layer bundles, and face-on handoff to 2D. Add localized reflow and cached geometry. | Nonadjacent links and cycles retain direction. The same element stays selected across projections. Return restores the stack; ordinary zoom does not relayout the whole model. |
| 5 — Second notation family | BPMN profile/compiler, typed validation, supported XML/DI import/export boundary, and the chosen permissive viewer/renderer adapter. Add sequence/activity views when their supplied data is ready. | A valid process fixture renders with pools/lanes/gateways/messages for the declared subset. An invalid cross-pool sequence flow produces a diagnostic. A software scenario without BPMN semantics retains a suitable fallback. |
| 6 — Coordinated investigations | Prepared trace/coverage/gap/WIP/priority answers, paired coverage views and matrix, code bindings, evidence inspector, push to talk, and short narration. | Matrix, diagram, and code evidence share selection and metric definitions. Missing/unloaded/stale evidence stays distinguishable from a proven gap. A spoken follow-up retains its scope and source revision. |
| 7 — Live updates and integration | Revision reconciliation, bounded refresh/diffs, durable view state, device tuning, and host adapters for later Spec Editor embedding. | A branch update preserves pins and unaffected geometry. Obsolete jobs and prepared responses are discarded. Reopening restores navigation. Worker/camera behavior is verified in the actual embedded host before promising compatibility. |

UML and BPMN plugins need not wait for all investigation features. Their shared ports and semantics are established in milestones 0–2, and the small BPMN experiment should expose integration problems before the main BPMN milestone. A minimal voice-provider fixture can likewise be wired into the initial intent dispatcher. Captured UI screens and live scenario demonstrations follow these milestones through Spec Editor integration.

## Measurements and meaningful verification

Use a captured real graph plus explicit stress cases: roughly 3,000 elements/20,000 links and a 10,000/100,000 scale case; deep hierarchy, many parallel links, cycles, high-degree nodes, long labels, and partial data. Generated fixtures test scaling, while real snapshots test semantic usefulness. Record total graph size separately from visible glyph/label counts.

Initial targets to evaluate, rather than claims of achieved performance: approximately 60 fps camera movement on desktop and at least 30 fps on the touch baseline; selection feedback within 100 ms at the 95th percentile for loaded objects; a useful cached overview within two seconds on the reference project. Measure frame-time percentiles, long tasks, memory, load/hydration, worker layout/routing, and position displacement. Renderer choice follows these measurements and task usability, rather than published maximum-node claims.

Automate tests at boundaries where errors change meaning or navigation: parallel relationship preservation; snapshot/schema capability handling; reversible source mapping of folded members and bundles; BPMN invalid-flow rejection; notation fallback; zoom-anchor preservation; selection/history across renderer handoff; stale-job rejection; and coverage definitions shared by matrix and graph. Use end-to-end journeys with real data. Browser touch emulation supplements physical-device testing and cannot replace it.

The first implementation increment should deliver milestones 0 and 1: a small working app opening the existing graph, with shared navigation and a real touch trial. Milestone 2 then makes library selection concrete before investing in the full notation and 3D experiences.
