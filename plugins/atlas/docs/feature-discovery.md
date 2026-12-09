# Knowledge graph visualization feature discovery

The current [coverage workspace](coverage-workspace.md) implements paired hierarchies, a synchronized matrix, explicit producer assessments/freshness, evidence inspection, and reversible map navigation. [Scenario investigations](scenario-investigations.md) add exact cross-aspect paths and linked gap/WIP/priority presentations with producer ordering. Broader capabilities below remain the discovery roadmap; see [implementation status](implementation-status.md) for delivered scope and verification.

The visualization presents prepared slices of methodology based knowledge. People navigate within an aspect, follow traces between aspects, and inspect coverage between knowledge and code. An upstream LLM or analysis service supplies the semantic results; this project develops their presentation and human interaction.

## Agreed starting point

- The first workflow is visualizing knowledge slices, navigating within and between aspects, and presenting coverage between aspects and between requirements and code.
- The target scale is thousands of elements and tens of thousands of links.
- The first host is a standalone local application. Spec Editor integration follows the initial application.
- Aspect organization and scenario organization are both valuable and should be explored as complementary views of the same model.
- The primary metaphor is one continuous zoomable knowledge map. Aspects form regions; specialized representations expand within their regions and retain the surrounding context. A selected scenario can focus related elements across several aspects.
- Navigation follows a Figma style canvas with continuous pan and zoom, nested detail, an overview minimap, and remembered return locations. Entering an aspect fills the working viewport without changing scope. Selection, camera movement, and explicit filtering are independent actions.
- Domain-appropriate notation is selected from explicit semantics and profiles: UML for suitable software views, BPMN for business processes, and an explicit ER convention where useful. Model glyphs and relationship semantics remain independent of canvas navigation. See [UML notation](uml-notation.md) for the software profile.
- Dependencies must use permissive open-source licenses. Desktop and a physical touch laptop or tablet participate from the first implementation milestone.
- The demo focuses on knowledge graph visualization. Scenario demos with captured screens or a running UI belong to a later Spec Editor integration milestone, building on its existing screen capture and test scenario support.
- Touch interaction and voice input and output are core requirements.
- Paired coverage views and a matrix belong in the demo, synchronized through the same selection.
- Each paired view preserves its own hierarchy in the initial layout.
- The initial voice experience uses push to talk commands, short spoken summaries, and follow-up questions.
- Analytics, gap detection, ranking, and semantic query interpretation belong upstream. Assume their results arrive in a convenient prepared format.
- Reference requests include an ER model, features in progress, unresolved requirements or code gaps, and priority tasks.

## Existing model

Spec Editor elements have an ID, aspect, element type, title, lifecycle status, hierarchy, typed relationships with roles, derivation and coverage references, tags, attributes, provenance, and Markdown content. Relationship entries can also contain creation or confirmation timestamps and endpoint fingerprints used to detect links that need review.

The methodology defines aspects, element types, attributes, allowed relationship endpoints, cardinality, required relationships, and optional visualization hints. The effective methodology can include kernel additions; reading only the raw project YAML would miss part of the runtime model. Visual hints already support embedded children, flow relationships, lanes, and layout preferences.

The current composition contains nine aspects: eight from the project methodology and Decisions from the kernel. Their declaration order is one possible [layered projection](layered-views.md), while their relationships can cross several layers and run in different directions.

The existing frontend includes graph profiles, hierarchy navigation, filtering, health indicators, editing, and saved positions. It uses React Flow and Dagre. These provide useful integration experience and a baseline for evaluating improvements.

The scenario hierarchy includes user goals, detailed scenarios, and steps. Steps connect through `next_step` and link to UI elements through `interacts_with`. The UI aspect contains sections, screens, widgets, and controls. This supports scenario navigation across aspects using graph elements alone. Later screen based demos can bind these same elements to captured or running UI assets.

A direct frontmatter scan of `spec-editor2/aspects/` on 17 October 2026 found approximately 3,000 element files and 8,200 entries under explicit `relationships` mappings, plus hierarchy and derivation references. These are file and record counts, not a count of unique logical edges; legacy shorthand and inverse records require normalization.

Relevant source files in the sibling project:

- [Element and relationship models](../../spec-editor2/src/storage/models.py)
- [Methodology schema and composition](../../spec-editor2/src/config/methodology.py)
- [Storage interface](../../spec-editor2/src/storage/adapter.py)
- [Methodology aware Markdown parser](../../spec-editor2/src/storage/parser.py)
- [Graph index](../../spec-editor2/src/storage/graph_index.py)
- [Existing frontend graph model](../../spec-editor2/packages/frontend/src/graph/model.ts)
- [Existing graph profiles](../../spec-editor2/packages/frontend/src/graph/profile.ts)
- [Existing health rules](../../spec-editor2/packages/frontend/src/graph/health.ts)
- [Saved layouts](../../spec-editor2/src/mcp/view_layout_tools.py)
- [Version and change queries](../../spec-editor2/src/mcp/diff_tools.py)

## Product hypothesis

A methodology overview introduces the aspects and relationships available to explore. Users can choose an aspect, a scenario, or a prepared question to open a relevant slice. A short spoken summary can highlight the referenced elements and describe the scope and supplied findings.

The default overview represents the whole project through aspect regions, grouped members, counts, and aggregate relations. Users can navigate into an aspect and its hierarchy before asking a narrow question. [Canvas interaction](canvas-interaction.md) illustrates this through three states: a project overview, detail within a large aspect, and a transition to another aspect by following a relationship.

Choose an aspect to explore its instances, or select a connection between aspects to inspect their traces and coverage. A scenario becomes a focus that selects a related slice across those same aspects. Both entry points preserve canonical element IDs and selection. Scenario steps appear as graph elements and transitions in the initial demo.

Each slice uses a suitable visual form: ER cards for data entities, step flows for scenarios, a board for work in progress, a ranked list for priority tasks, or paired sets and a matrix for coverage. Map views use expandable groups and semantic zoom; readable content and evidence appear as users move into detail.

The [knowledge map concept](concepts/knowledge-map-v1.png) shows the general workspace with a scenario in focus and an ER model expanded inside the Data region. It was generated with the built-in image tool using this [prompt](concepts/knowledge-map-v1.prompt.txt). The example topology and labels are schematic.

Five independent concepts guide the workspace: the ontology defines meaning; the slice defines the material in focus; the representation determines its visual form; an analytical lens highlights supplied properties; navigation context retains selection, scope, and history. Changing representation or lens should preserve canonical identities and the path back.

Specialized coverage investigations remain part of this environment. Their paired views and matrix illustrate one combination of slice, representation, and lens. The general map should also support a single aspect or several connected aspects without requiring a coverage interpretation.

A [layered 3D alternative](layered-views.md) is under evaluation. Each aspect retains a local 2D graph in its suitable notation on a plane. The compact cylinder provides an overview; separating the planes and focusing one graph gives a potential route into the existing 2D interaction. This projection shares scope, selection, and canonical identities with the flat map.

Switching projections preserves selection, scope, and back navigation. Within a projection, filters and updates preserve positions where possible. A spoken request such as "show the missing implementation for this scenario" carries the current selection and scope to the upstream service and displays its prepared response.

## Proposed capabilities

| Capability | User outcome | Initial scope |
| --- | --- | --- |
| Methodology driven visual vocabulary | Understand types, roles, direction, cardinality, and the ontology behind a slice. | Foundation. |
| Continuous knowledge map | Navigate aspect regions, nested groups, and elements through zoom and expansion, with local specialized representations and retained spatial context. | Primary product concept. |
| Scenario exploration | Inspect goals, steps, transitions, and their traces into other aspects. | Graph presentation in the demo; real screen demos later. |
| Aspect exploration | Read one aspect in an appropriate notation, including an ER model for data entities. | First prototype experiment. |
| Focused traceability | Follow supplied paths between aspects and into code, with inspectable intermediate elements. | First prototype experiment. |
| Coverage presentation | Inspect prepared coverage between two sets and find uncovered, partially covered, or unknown items. | Paired views and a synchronized matrix in the demo. |
| Prepared work views | Inspect features in progress, unresolved requirements, and ranked tasks with their supplied explanations. | Small prepared fixtures demonstrating each result shape. |
| Touch interaction | Select, pan, pinch to zoom, move between scenario steps, and open details without hover or precise edge targeting. | Core interaction design. |
| Voice interaction | Use push to talk to request a slice, refer to the current selection, hear a short summary, and answer follow-up questions. | Core interaction design with replaceable speech adapters. |
| Stable navigation | Retain orientation through filtering, expansion, and updates using pins, breadcrumbs, search, and back navigation. | Core interaction design. |
| Coordinated views | Preserve selection across ontology, graph, matrix, code, and Markdown presentations. | Paired views and matrix share selection in the demo. |
| Relationship fidelity | Preserve parallel relationships, roles, unresolved targets, hierarchy, derivation, and review metadata. | Foundation. |
| Live updates and saved investigations | Update prepared results without resetting the user's place and reopen a scope, filters, and pins. | After initial interaction experiments. |
| History and visual authoring | Compare supplied versions or edit through the authoritative domain API. | Later milestones. |

## Coverage experiments

Start with two aspects or one aspect and a set of code symbols. The prepared result defines the eligible sets, relationship meaning, coverage units, counts, and item states.

The paired presentation places the sets side by side. Selecting a requirement highlights its implementing symbols; uncovered requirements stay visible and selectable. Bundled connections expand into their original mappings. The two sides may use different visual forms, such as a scenario step flow and a code tree.

The matrix uses the same sets, scope, filters, and prepared coverage as the paired presentation. Selecting a source element highlights its matrix row and related targets; selecting a target highlights its column and related sources. Selecting a cell focuses the corresponding pair and opens its evidence in the shared inspector. An uncovered source stays selected even if it has no counterpart. Counts must refer to the supplied coverage unit; the number of edges does not automatically equal the number of covered requirements.

Saved screen captures and running UI presentations are later integrations with Spec Editor. Screen regions can bind to the same element IDs and selection model used by the graph and matrix.

The comparison should test whether users can locate a gap, understand what is covered, and explain a trace. The visual metaphor should preserve the distinction between missing evidence, partial coverage, and unavailable information.

## Touch and voice interaction

Touch navigation should provide generous targets and visible controls for every essential action. Tapping selects; double-tapping or an explicit Open control enters a group; canvas dragging pans; pinching zooms around the gesture center. Scenario controls move between steps. Gesture behavior depends on the active presentation, and selection remains distinct from scope changes and any future edit mode. Edge details should also be reachable through node relationship lists.

Voice requests begin with a push to talk control. Voice and touch actions use the same navigation state and intent vocabulary. "Show the code for this" includes the selected element IDs, active scope, and revision. A response can change the presentation while retaining a route back. Local actions such as selecting an existing result or pausing speech can execute immediately; analytical requests go upstream. Follow-up questions retain the active scope, and the user can answer by voice or a visible control.

Short spoken summaries use prepared text with references to elements or steps. The user can start, pause, stop, replay, and read the transcript. Segment transitions can highlight the corresponding objects without continuously moving the viewport. Media references are an optional extension for later screen based demos.

[Pointer Events](https://developer.mozilla.org/en-US/docs/Web/API/Pointer_events) provide a common browser input model for mouse, pen, and touch. Speech recognition should sit behind an adapter: [browser support varies](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition), so the chosen host, languages, and need for offline use will determine the implementation.

## Rules that preserve meaning

Containment, dependency, derivation, and evidence express different things. Their visual encodings and traversal policies must retain those differences. A dependency cycle can be valid even where a containment cycle is invalid.

Edge identity must preserve at least source, target, relationship type, and role, together with the originating record. The current frontend deduplicates by source, target, and relationship type, so it should not serve as the authoritative import format when roles or metadata differ. Inverse records can be combined for display only when their equivalence is declared or established by the adapter, and the original records remain available for inspection.

An aggregate connection must reveal its underlying members and the number of relationships it summarizes. A path through hidden elements must identify those elements when expanded. Neither operation should create an apparent direct relationship that the underlying model does not assert.

Gap detection requires an explicit expectation. A missing required relationship, a recommended test link, an unresolved target, and evidence unavailable from the current adapter are different findings. Absence in a filtered or partially loaded view is insufficient to diagnose absence in the model.

A changed endpoint fingerprint means a relationship needs review; it does not prove the relationship is incorrect. Lifecycle status, structural coverage, evidence freshness, and test execution results should remain separately inspectable. A link to a test does not establish that the test passed for the current revision.

Prepared findings should carry their explanation, relevant references, graph revision, scope, and any limits supplied by the producer. The visualization displays these results without implementing independent gap detection or priority ranking. The renderer supports concepts supplied by the effective methodology.

## Proposed implementation boundaries

The base graph comes from the existing Spec Editor project through a read-only adapter and reproducible captured snapshots. Prepared views supplied by an upstream LLM or analysis service add semantic projections, findings, coverage, and spoken summaries, initially represented by local fixtures. Media bindings are an optional extension for later integration. See [Prepared views](prepared-views.md) for the draft contract and the [implementation plan](implementation-plan.md) for source integration.

The visualization normalizes stable IDs, checks structural references and notation mappings, selects a suitable presentation, computes layout, and manages interaction. It can filter or expand material already supplied. Requests requiring new analysis return to the producer with the current context; omitted source detail can be fetched through the source adapter.

```mermaid
flowchart LR
    S[Spec Editor source adapter] --> K[Canonical graph and ontology]
    A[Upstream LLM or analysis service] --> B[Prepared view]
    K --> C[Notation projection and layout]
    B --> C
    C --> D[Graph matrix or work view]
    E[Touch voice and keyboard] --> F[Shared navigation state]
    F --> C
    F --> G[Request with selection and scope]
    G --> A
    B --> H[Narration and transcript]
    F --> H
```

Keep view settings and cached positions separate from domain facts. Reuse the existing Spec Editor mutation API for eventual authoring so validation, attribution, concurrency behavior, and persistence remain consistent.

## Rendering and layout options

React and TypeScript are the proposed starting point because the existing frontend uses them. The current [library evaluation](library-evaluation.md) supersedes the early options below and defines experiments against representative tasks and data.

| Candidate | Reason to evaluate it | Tradeoff to measure |
| --- | --- | --- |
| React Flow | Existing integration and flexible cards for focused exploration and editing. | Cost of rich nodes, updates, and large visible subgraphs. Its [performance guidance](https://reactflow.dev/learn/advanced-use/performance) recommends selective subscriptions, memoization, and collapsing large trees. |
| Sigma.js | WebGL rendering for a dense overview. Its [rendering documentation](https://www.sigmajs.org/concepts/rendering/) describes GPU drawing and picking. | Readable content, compound groups, accessible interaction, and editing would need additional design and implementation. |
| ELK Layered — excluded | Technically relevant compound/port layout, as described in the [algorithm reference](https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html). | Its EPL-2.0 license does not meet the subsequently agreed permissive-only constraint; see [library evaluation](library-evaluation.md). |

A hybrid overview and detail renderer is worth testing if a single renderer fails the required tasks. It introduces coordination cost, so it should follow a measured need. Use background computation, visible subgraph limits, and explicit cancellation where the host supports them; verify worker behavior in IDE webviews before depending on it.

## First prototype proposal

The [knowledge map concept](concepts/knowledge-map-v1.png) illustrates the general workspace. The [coverage concept image](concepts/coverage-hierarchy-v1.png) illustrates one specialized investigation with fictional example data, generated with the built-in image tool using this [prompt](concepts/coverage-hierarchy-v1.prompt.txt).

Prototype a standalone local application using the existing graph plus prepared results. Begin with a whole-project map, enter a large aspect and its nested groups, select an element, follow a relationship to another aspect, and restore the source view. Use grouped data and aggregate relations to represent thousands of elements. Then introduce scenario focus and local representations such as ER, preserving identities and navigation context.

For the coverage investigation, show requirements and code in paired views with a synchronized matrix and shared inspector. Selecting a node, row, column, or cell preserves a consistent focus across these presentations and a route back to the map. Touch navigation and push to talk commands use the same state, and prepared responses include short spoken summaries or follow-up questions.

Prepare a small fixture set for an ER model, features in progress, code gaps, and priority tasks. Use the same shell, inspector, navigation history, and voice and touch controls across these presentations. A realistic scale fixture should exercise thousands of elements and tens of thousands of links, while each visible slice remains scoped to its purpose.

Evaluate whether users can understand a slice, navigate between aspects, locate an uncovered requirement, and follow a trace into code. Measure consistency of selection across views, readability, navigation errors, touch usability, voice corrections, layout stability, responsiveness, and memory. The [implementation plan](implementation-plan.md) proposes initial targets for desktop and a physical touch device.

## Questions for discussion

1. Which touch devices and spoken languages should the first prototype support?
2. Which prepared slice should anchor the first demo, and what fields should its inspector expose by default?

The [implementation plan](implementation-plan.md) now defines the architecture and delivery order. Exact touch hardware, spoken languages, and inspector defaults can be refined during the initial working milestones; prepared fixtures can represent the upstream analytics producer.
