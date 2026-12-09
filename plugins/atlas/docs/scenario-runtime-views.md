# Scenario and runtime views

17 October 2026. The first [BPMN task/sequence-flow subset](bpmn-scenarios.md) is now implemented alongside the [software UML subset](uml-notation.md). Rich process semantics, a representation registry/selector, and HOST runtime views remain proposals below.

Choose notation by the question and the available semantics. A software project can use BPMN for a workflow, UML deployment for runtime placement, and UML components/classes for structure. The same canonical element can appear in several views, with shared selection, connection inspection, source references, and Back navigation.

| Question | Proposed view | Knowledge represented |
| --- | --- | --- |
| What user goals does this product support? | Existing UML use-case overview | High-level scenarios and their trace relationships. |
| How does this scenario proceed? | BPMN process detail | Detailed scenario, steps, explicit control flow, and prepared participants/events/conditions. |
| Where does this run, and which version is deployed? | UML deployment detail | HOST environments, supplied runtime/artifact bindings, endpoints, and revision facts. |
| How does a change reach that environment? | Delivery workflow, potentially BPMN | Supplied build/test/package/deploy/verify/rollback stages and conditions. |

## BPMN for scenarios

The captured project has 12 high-level scenarios, 39 detailed scenarios, 59 steps, and 31 `next_step` records. These counts belong to revision `3f24dd4e31e63356dabc239fa9d1459762ad30bf8f8ae3381799880170e6cabd`. They describe source records, not 31 already validated BPMN sequence flows.

The implemented profile maps a detailed scenario into a process context, its steps into generic tasks, and valid same-process `next_step` links into sequence flows. Parent and `consists_of` declarations establish membership, not execution order. A scenario without steps, such as `DSC-007` in this capture, retains its UML activity/trace view until a process is supplied.

[BPMN 2.0.2](https://www.omg.org/spec/BPMN/2.0.2) distinguishes sequence flow, participants, lanes, and message flow. Sequence flow cannot cross a pool boundary. Cross-aspect `implements`, `interacts_with`, and coverage links remain trace overlays and connection-dock records; they do not become BPMN control or message flows.

Task specialization, actors/lanes, gateway types, conditions, start/end events, and messages need explicit semantics. A title mentioning parallel tasks does not establish a parallel gateway. An upstream LLM may prepare these structures with source references and an explicit proposed/accepted state. The deterministic compiler validates them before rendering; missing facts remain visible as diagnostics or incomplete structure.

For the first usable example, prefer confirmed `DSC-035` (Coding Agent Fix Flow), which has three steps and two internal `next_step` records. `DSC-029` has seven steps and five internal flows and is useful for testing incomplete flow structure. `DSC-001` has a longer existing chain but is deprecated; preserve that lifecycle status if using it as a historical fixture.

The first increment reveals a process layout within the existing scenario frame; zoom controls visible tasks and flows. Task selection exposes code, requirement, and UI connections through the dock. Following a trace uses the destination's normal map location, with Back restoring the source camera. A representation selector is still planned; the current software profile consistently uses BPMN for scenarios with typed steps.

## Runtime and deployment for HOST records

The three captured HOST records describe different environments:

| Record | Available facts |
| --- | --- |
| `HOST-control` | Pinned control build, MCP/UI ports, build root, current revision, and revision retention. |
| `HOST-local` | Local UI/MCP ports, base URL, deployed/build revisions and timestamps, and a log channel. |
| `HOST-sn1` | Test host on the github-actions transport: repository, runner labels, workflow. |

Use [UML deployment notation](https://www.omg.org/spec/UML/2.5.1) as the default for runtime placement. A general deployment node with the declared `spec::host` stereotype accommodates an environment without asserting that it is a physical device. Specialize to a device or execution environment only when the supplied facts justify it. Nested services, deployed artifacts, and communication paths require explicit bindings. Port and revision annotations can already provide useful detail without inventing those relationships.

The current snapshot has very few HOST relationships; the two incoming `derived_from` records on `HOST-local` are provenance, not network links. File paths, shared ports, or a prose mention alone do not establish runtime containment, deployment, or a communication path. Where topology is unavailable, show environment facts and a clear incomplete-topology notice. File presence is not deployment evidence, and confirmed requirements status is not live service health.

Keep runtime placement and delivery workflow as separate selectable views. The Implementation file map stays available, sharing canonical IDs with artifact appearances in deployment views. Code revision, knowledge revision, observation time, and stale/unavailable evidence remain distinct. Display only allowlisted runtime facts; secret references are not part of this view.

## Implementation increments

1. Add a notation registry and view intent to navigation. Store representation, semantic-document revision, and camera in history. Keep the existing atlas as the overview and fallback; switching notation is explicit rather than triggered by every zoom threshold.
2. Extend the implemented Rust `BpmnDocument` and add a typed `DeploymentDocument`. Preserve source maps and distinguish source facts, prepared proposals, accepted semantics, and presentation objects. The initial BPMN compiler validates task ownership and flow endpoints; richer constructs and deployment bindings need additional validation.
3. Extend the delivered React Flow BPMN subset beyond generic tasks and explicit flows. `DSC-029` now exercises separate chains and deprecated tasks; `DSC-035` supplies a compact connected example. Worker layout, task selection, flow inspection/follow/Back, and close actions are implemented. Add prepared lanes, gateways, messages, and fixtures for invalid cross-pool flow before choosing a full interchange adapter.
4. Add a HOST deployment view using existing UML glyphs and environment facts first. Introduce service/artifact placement and communication paths as typed evidence becomes available. Add the delivery workflow only when stages and control semantics are supplied.
5. Extend semantic zoom and shared navigation tests across both views. Verify that process ordering is independent of ID order, parallel trace records survive, incomplete topology remains explicit, and an interrupted camera flight cannot restore an obsolete destination.

The delivered subset uses React Flow, rounded task glyphs, and orthogonal SVG sequence connectors with the existing camera and Dagre worker dependency. Compare the permissively licensed `bpmn-visualization` viewer if XML/DI fidelity requires it; `bpmn-moddle` can provide an XML model boundary, not layout. Their limitations and the excluded watermark-licensed `bpmn-js` dependency are recorded in [library evaluation](library-evaluation.md). No library was added for the initial subset. Full BPMN interchange and conformance remain separate acceptance gates.
