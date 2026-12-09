# Prepared views for knowledge visualization

The first runtime subset is now implemented: versioned Rust contracts, validated JSON import, local fixtures, explicit scope and lens state, supplied findings/evidence, document/context export, and reversible navigation. See [Prepared-view contract v1](prepared-view-contract.md) for the delivered fields, API, and interaction rules. Optional coordinated coverage is also delivered; see [the coverage workspace](coverage-workspace.md) for its exact fields and behavior. [Scenario traces and work](scenario-investigations.md) also deliver exact multihop paths and supplied gap/WIP/priority views. The broader producer model below includes planned capabilities such as narration and transport integration.

A prepared view is the proposed input boundary between an upstream LLM or analysis service and the visualization. The producer selects the knowledge, performs analytics, and supplies findings and summaries. The application presents the result and lets people navigate it through touch, voice, keyboard, and pointer input.

The initial format can be versioned JSON. Paired coverage views and the matrix consume the same elements, mappings, and coverage definitions, synchronized through shared selection. Push to talk requests carry that selection and scope; short spoken summaries and follow-up questions accompany prepared responses. Media assets are an optional extension for later Spec Editor integration. The fields below describe a draft for discussion; their final names and schema remain open.

## Information supplied by the producer

| Part | Information | Purpose |
| --- | --- | --- |
| Identity and scope | Format version, view ID, originating request ID, project ID, source revision, title, scope, completeness or loading limits. | Keep responses tied to the correct investigation and distinguish a slice from the entire model. |
| Methodology | Relevant aspects, element types, relationship definitions, labels, roles, and applicable visual hints from the effective ontology. | Let the application explain the vocabulary and choose suitable visual forms. |
| Elements | Stable IDs, titles, aspect and type, lifecycle state, attributes, parent references, content references, and provenance references. | Reuse selection and inspection across presentations. |
| Groups and detail levels | Stable visual group IDs, nesting, member references, total counts, summaries, and child or content loading references. | Support project overview, aspect navigation, and progressive disclosure at realistic scale. |
| Relationships and paths | Stable relationship IDs or record references, endpoints, type, role, metadata, and ordered paths or group membership. | Display traces without guessing omitted intermediate links. |
| Relationship aggregates | Type, direction, source and destination groups, member references or continuation, and explicit count units. | Show bundles and off-screen destinations that can expand to their original mappings. |
| Code targets | Repository ID, revision, path, symbol, optional line range, and source reference. | Present graph to code mappings and open a specific location. |
| Findings and ranked items | Finding kind, related IDs, explanation, evidence references, prepared ordering or score and its meaning. | Show code gaps, unresolved requirements, work in progress, and priority tasks. |
| Coverage | Source and target set IDs, eligible members, metric definition, direction, states, numerator and denominator, and evidence mappings. | Present one semantic result as paired sets, a matrix, or annotated media. |
| Optional media extension | Asset ID, location, media type, caption, source revision, capture or generation origin, bound element IDs, and optional screen regions. | Later integration of captured screens and running UI targets. |
| Presentation hints | Preferred renderer, groups, orientation, fields to expose, initial focus, and optional saved positions. | Express intent while allowing the application to adapt to the screen and input device. |
| Optional layered projection | Aspect IDs, layer order, per-aspect local positions, plane transforms, spacing, visibility, and camera pose. | Support a compact stack, separated layers, and face-on detail using the same knowledge identities. |
| Notation mapping | Notation family and version, typed semantic document, mapping/profile version, diagnostics, and source references; for example UML ownership/multiplicity or BPMN process/event/flow semantics. | Choose a suitable notation and validate its supported subset while retaining the source meaning. |
| Spoken responses | Language, short summary, referenced element IDs, and optional segments or audio assets. | Coordinate spoken explanation with visible knowledge. |
| Follow-up questions | Question ID, prompt, optional choices, and retained request context. | Let users answer through push to talk or visible controls. |
| Available follow-ups | Named intents, targets, labels, and optional producer continuation tokens. | Request another slice or expand content that was not supplied. |

For example, an ER presentation needs entities, fields, references, and cardinalities. A priority presentation needs ranked items and explanations. Both can refer to the same canonical elements and open the same inspector.

Coverage data must include the definition of what is counted. "Eight of twelve eligible requirements have implementation evidence" is a different measure from "eight code symbols implement some requirement." Partial and unknown states need their supplied meanings, and evidence mappings should remain inspectable.

## Presentation boundaries

The producer supplies semantic results and declarative presentation hints. The application chooses layouts, sizes, readable detail levels, and gesture behavior for the current device. A single prepared result may support several visual forms, so the producer need not compute pixel coordinates.

The general workspace presents one continuous knowledge map. Presentation hints may describe aspect regions, nested groups, local representations, and focus membership across regions, all referring to stable element IDs. An ER model can expand inside Data while the neighboring regions remain visible. A coverage investigation can present the same identities through paired views and a matrix, with navigation context retaining the route back.

The [layered alternative](layered-views.md) maps aspect IDs to graph planes. Plane order and transforms are presentation state; actual cross-layer relationships attach by canonical endpoints and preserve their direction, including nonadjacent connections. Focusing or facing a plane toward the viewer preserves the same selection and scope.

Keep ontology, slice, representation, analytical lens, and navigation context independent. A supplied coverage finding or priority ranking should not require a fixed arrangement of regions or panels, and a scenario focus should not imply direct edges between all its members.

Notation depends on domain semantics and view intent. A UML mapping preserves the original relationship type and role and explicitly identifies ownership, association, dependency, generalization, or realization where applicable. A BPMN mapping supplies typed processes, events, tasks, gateways, and flows as needed. Relationship names alone do not establish these semantics. See [UML notation](uml-notation.md) and the notation registry in the [implementation plan](implementation-plan.md).

Prepared analytical answers complement the base graph loaded through a Spec Editor adapter. The whole-project map does not require an LLM response before it can open. Deterministic projection, grouping, notation validation, and layout belong in the visualization pipeline; semantic findings and inferred domain interpretations retain their upstream provenance. Camera movement and detail selection run locally.

The initial whole-project overview needs prepared hierarchy and aggregates before an analytical question is asked. Visual groups can contain many elements and reveal deeper detail on demand, while their identities and known layout anchors remain stable. Group membership is presentation information and must remain distinct from domain parent or relationship records.

The application checks structural consistency, including ID references and supported format versions. It keeps supplied facts, derived findings, and media origins identifiable in the inspector. Missing content can be marked as unloaded and fetched through a follow-up; the application does not independently label it a knowledge gap.

In the later media extension, UI assets bind to stable model IDs. A screenshot region uses coordinates relative to the original image dimensions so it remains attached during scaling. A live UI target can supply a route and bindings as another asset capability. The knowledge graph demo can load prepared views without media assets.

## Shared navigation intents

Touch, voice, and keyboard produce the same kinds of actions: select elements, change presentation, focus a scope, inspect a relationship, open code, follow a trace, move between scenario steps, request a new slice, and control narration.

Camera position, zoom, current aspect and group path, selection, expanded groups, scope, lens, and return anchors are separate state. Entering a group or following a relationship moves the camera and reveals detail without implicitly filtering the project. A return action restores the source state. See [Canvas interaction](canvas-interaction.md) for the agreed behavior.

Selection can represent source IDs, target IDs, and a focused pair or mapping. A matrix row and a graph node refer to the same source ID; a column and its target node refer to the same target ID. Selecting an empty cell can retain both IDs and display its supplied coverage state. Views share scope and filters, and preserve selection when a counterpart is absent.

A request for new analysis carries the current context. For example, the spoken request "show the code gaps here" can become:

```json
{
  "requestId": "request-42",
  "intent": "request_view",
  "query": "show the code gaps here",
  "context": {
    "projectId": "example-project",
    "sourceRevision": "revision-7",
    "viewId": "scenario-view-3",
    "selectedElementIds": ["SCN-007"],
    "scope": { "elementIds": ["SCN-007"], "aspects": ["user_scenarios"] }
  }
}
```

The response refers to its originating request. The application can show progress, cancel the request, and avoid replacing the current view with a delayed response from an earlier investigation. Local navigation within already supplied data can happen immediately.

## Initial prepared examples

Use a coherent example model across a whole-project overview, nested aspect groups, an inter-aspect navigation trace, an ER model, coverage against code, features in progress, and a ranked task list. The overview and groups support thousands of elements through summaries and aggregate mappings. The coverage example drives paired views and a matrix with the same IDs and mappings. Stable IDs should make it possible to switch between results while retaining selection.

Prepare short summaries and follow-up questions for the example requests, referring to the same elements as the coverage and gap explanations. This lets the first prototype test touch navigation and push to talk interaction while the upstream producer is represented by local files. Screen based scenario demos follow through later Spec Editor integration.
