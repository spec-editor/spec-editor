# Scenario tasks and sequence flows

Detailed software scenarios with owned steps now render as a BPMN task/sequence-flow subset inside the continuous atlas. High-level scenarios retain UML use cases; scenarios without typed steps retain their existing UML/trace presentation.

Search `DSC-029`, or zoom into its region. Its seven tasks form two declared chains: `STE-039` → `STE-040` → `STE-041` → `STE-042` → `STE-043`, and `STE-057` → `STE-058`. The latter steps are deprecated and carry visible lifecycle labels. A notice explains that no connecting flow is declared. See the [running application preview](screenshots/bpmn-scenario.png).

Selecting the scenario or a task preserves visible process flows. Click a **Sequence flow** label to inspect its original records and follow either endpoint; Back restores the source camera and selection. Selecting a task exposes its other relationships through the connection dock.

## Supported semantics

The [Rust compiler](../crates/viz-core/src/bpmn.rs) produces `BpmnDocument` under profile `software-scenario-bpmn-v1`, served at `/api/bpmn` with the same source revision as `/api/snapshot` and `/api/uml`.

| Source | Projection |
| --- | --- |
| `user_scenarios.detailed_scenario` | Process context with the scenario's canonical ID. |
| `user_scenarios.step` with a valid owner | Generic task retaining ID, name, and lifecycle status. |
| Step `parent`, scenario `children`, or scenario-to-step `consists_of` | Membership. A valid explicit parent takes precedence; conflicting fallback claims produce a diagnostic. |
| Same-process `next_step` | Every declared sequence flow, including multiple outgoing branches and multiple incoming joins, retains its source record ID and role. Parallel endpoint-pair records share geometry and remain inspectable together. |
| Relationship `metadata.bpmn.condition` string | Supplied condition text in the connector label. Roles, titles and prose are not used to synthesize conditions. |
| Other knowledge relationships | Existing traces in the inspector/dock, separate from process control flow. |

Task shapes and solid sequence connectors with filled arrowheads are based on [BPMN 2.0.2](https://www.omg.org/spec/BPMN/2.0.2). The surrounding frame, IDs, counts, and lifecycle labels are application context. The frame does not assert a participant/pool. Events, task specializations, lanes, gateways, conditions, and messages are not inferred. Supplied `metadata.bpmn.condition` text is displayed as source annotation; it is not evaluated. This is a visualization subset rather than full BPMN conformance, execution, or XML/DI interchange.

Cross-process or unresolved flow endpoints produce diagnostics; their original records remain inspectable. Multiple distinct outgoing destinations and incoming joins are all visible as ordinary sequence flows, without branch/join diagnostics. Branch exclusivity, synchronization and gateway behavior require explicit producer semantics; the view displays the declared graph. Disconnected membership stays visible with a notice. Titles and prose do not supply missing control semantics.

## Layout and interaction

The atlas worker uses Dagre for top-to-bottom positional constraints, with increased rank and sibling spacing. Alternatives occupy separate columns; their declared paths return to the join below. Task order follows flow rather than ID order. Parallel endpoint-pair records share a positional constraint and one route while preserving all record identities.

After remembered geometry and pins are applied, the worker routes each distinct endpoint pair through ordered boundary ports and obstacle-aware orthogonal lanes. Single-path forward sequences use centered ports; outgoing branch and incoming join ports are ordered independently. A second pass penalizes shared segments and crossings. Feedback/self loops use side lanes. Routes avoid task interiors and prefer staying inside the scenario frame. The scene places labels on available route segments and hides labels that cannot fit at that zoom; connectors remain available for selection. Camera and selection never reroute the graph. Complex nonplanar graphs may still require crossings; failed bounded routes retain the ordinary connector fallback and are counted in `atlas.bpmnRouteFailures` rather than withholding records.

Live edits preserve all unchanged task/frame coordinates. New links route against those actual coordinates; they do not move tasks merely to resemble a fresh layout. A fresh model with declared branches uses the side-by-side layout, while newly authored branches keep the user's spatial context. The regression fixture verifies separate paths, frame containment, no task-interior crossings and no shared segments, including loops and live pins.

Process geometry is built once per capture. Camera movement and selection do not run layout. Semantic zoom reveals/folds processes and culls off-screen tasks. Visible sequence flows are exempt from overview budgets and selection filtering. Step-to-owner membership/refinement traces stay in the dock to keep labels readable. Cross-aspect navigation shares canonical IDs and history.

Capture `c93f9b495d82c0362cef9a9044a521962c66b32e73146d7e2919d9e952f33227` has 20 scenarios with steps, 59 projected tasks, 29 accepted sequence-flow records, two rejected cross-process flows, and six process notices for disconnected groups. Source data changes independently.

Rich BPMN semantics and runtime/deployment views remain in the [scenario/runtime design](scenario-runtime-views.md). An upstream producer can supply typed participants, events, gateways, and conditions with provenance for compiler extensions.


## Editing and integration contract

The owner's accepted `next_step` rule is many-to-many: each record connects one step to one step, with multiple outgoing alternatives and incoming rejoins allowed. The host's effective methodology remains authoritative. Under `many-to-many`, Atlas permits both branch and join creation. Legacy `1-to-1` retains its occupied-endpoint refusal; `1-to-many` permits a branch to a fresh destination and refuses a second incoming link to an occupied target. Existing stored flows remain visible regardless of the creation rule.

The portable [branch/join fixture](../crates/viz-core/fixtures/bpmn-branches.snapshot.json) contains five tasks and seven records, including parallel evidence and one explicit condition. `npm run test:wasm` compares it against native Rust alongside the full real model. The built-plugin harness can add it without touching source files: `/?scenarioFixture=complete&nextStep=many-to-many`; `scenarioFixture=authoring` starts before the alternative links, and `nextStep=1-to-1` or `1-to-many` exercises legacy refusals. See the [branch and join preview](embedding/screenshots/bpmn-branches.png).
