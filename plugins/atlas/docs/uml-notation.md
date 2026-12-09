# UML notation for knowledge maps

UML is the software-oriented notation profile for suitable structures and behavior. [Data Entities now uses an ER projection with Crow’s Foot and UML data-model presentations](er-data-model.md); associations do not imply navigability, and multiplicities appear only when supplied. Other domains use their own profiles, including BPMN for business processes; the [implementation plan](implementation-plan.md) describes notation resolution and semantic validation. The continuous canvas, semantic zoom, minimap, touch navigation, voice commands, selection, and scope behavior remain as described in [Canvas interaction](canvas-interaction.md).

Package, component, dependency, and artifact notation follows [OMG UML 2.5.1](https://www.omg.org/spec/UML/2.5.1/PDF), especially sections 7.7.4, 11.6.4, 12.2.4, and 19.3.4. A dependency points from its client toward its supplier. Counts and navigation controls are application overlays.

## Implemented software profile

The [versioned profile](../profiles/software-waterfall-uml.json) maps the current software methodology. The [Rust compiler](../crates/viz-core/src/uml.rs) produces a typed `UmlDocument`, served at `/api/uml` with the same source revision as `/api/snapshot`. Rust generates its TypeScript contracts. The renderer consumes these semantics rather than guessing notation from a label during zoom.

This is a visualization subset, with explicit ownership and endpoint checks; it is not a full UML metamodel validator, UML authoring tool, or XMI exporter. `spec::` identifies this application's declared extensions, rather than standard UML or SysML stereotypes.

| Knowledge | Preferred presentation |
| --- | --- |
| Aspects and presentation groups | Tabbed package notation, respectively `«spec::aspect»` and `«spec::view»`. Membership is a view reference, not an assertion of model package ownership. |
| Modules and architectural components | UML components. UI section/screen/widget/control types extend the component presentation with `spec::` stereotypes. |
| Data entities and fields | The [ER projection](er-data-model.md) is the default atlas presentation, with Crow’s Foot and UML data-model modes. The shared UML document retains Class/Property identity and supplied `spec::required` / `spec::uniqueValue` tags. |
| High-level scenarios | Use-case ellipses; expanding their context reveals related nested behavior. |
| Detailed scenarios and steps | The UML document retains activity/action mappings. The canvas uses the [BPMN task/sequence-flow subset](bpmn-scenarios.md) for scenarios with typed steps; other scenarios retain UML/trace presentation. |
| Source requirements and nonfunctional requirements | Artifacts with `«spec::requirement»` or `«spec::nonFunctionalRequirement»`. |
| Code/build artifacts, test cases, deployment records | Artifacts, with declared custom stereotypes for test cases and deployment records. Supplied operations are shown in a separate compartment. |
| Code directories, files, and requested changes | Directory package references and named file artifacts use declared code locations. A `change_request` attribute supplies `«spec::changeRequest»`. The [code map](code-map.md) separates file evidence and occurrence identity from domain ownership. |
| API endpoints and hosts | Interfaces and deployment nodes, respectively. |
| Metrics and decisions | Metric classes or dashboard components with custom stereotypes; decisions are `«spec::decision»` artifacts. |
| Unknown types | Artifacts carrying their canonical type as a `spec::` stereotype; raw records remain inspectable. |

Visual grouping preserves canonical identities. Package ownership, association multiplicity, inheritance, composition, and realization must come from explicit semantics or a declared mapping. A temporary selection or query group carries references and a visible scope indication rather than silently asserting ownership.

The compiler resolves valid same-aspect parent/child declarations and unique entity-to-field ownership. A containment cycle is detached in the projection with a diagnostic. An unowned or ambiguously owned field stays visible as an artifact with a diagnostic. Source records remain intact. Database uniqueness uses `spec::uniqueValue`; it is distinct from UML collection-property uniqueness.

## Relationship meaning

The implementation renders entity-to-entity `references` as directed associations, action-to-action `next_step` as control flow, and other methodology traces as named dependencies. Associations/control flows use solid lines and open arrowheads; dependencies use dashed lines and open arrowheads. The original type, role, and metadata remain inspectable. An `implements` trace to a requirement stays a dependency. Realization triangles, generalization triangles, and composition diamonds require their corresponding meanings and are not inferred here.

Containment appears through nesting, without a composition diamond. Relationship-schema cardinalities constrain knowledge records and do not establish UML instance multiplicities. Association endpoint multiplicities remain unspecified until explicitly supplied domain semantics support them. Method-looking field titles are not converted into operations; operations come from the source `operations` attribute.

When endpoints collapse into view packages, their links become dependency bundles carrying all original source record IDs and record counts. Attribute-level links similarly aggregate to their owner; they do not silently become class associations. A bounded set of bundles is drawn, with shown/total counts in the footer and full records available through the inspector. Expanded frames show context; they do not add domain relationships.

When an element is selected, its visible local links are exempt from the overview budget, and the [connection dock](connection-navigation.md) exposes every captured connected relationship record, including off-screen and containment endpoints. Its cross-aspect navigation tethers are presentation overlays with explicit type/direction labels. Inspecting a diagram link retains the selected source as an anchor and exposes both endpoints.

Following a link can move against its direction. In the example, the user moves from COM-102 to code, while the `implements` dependency points from the code back to COM-102. The Return control restores navigation state and does not assert a model relationship.

Aggregate counts identify hidden members or mappings. They appear in annotations or UML notes, separately from class attributes and operations. Coverage matrices and analytical summaries remain coordinated presentations using the same IDs.

## Generated concepts

The [overview](concepts/canvas-overview-uml-v1.png), [detail](concepts/canvas-detail-uml-v1.png), and [follow](concepts/canvas-follow-uml-v1.png) concepts use fictional data and preserve the earlier three-state navigation story. They were created with the built-in image tool.

Their generation prompts are saved for [overview](concepts/canvas-overview-uml-v1.prompt.txt), [detail](concepts/canvas-detail-uml-v1.prompt.txt), and [follow](concepts/canvas-follow-uml-v1.prompt.txt). The final follow image also uses a [notation refinement](concepts/canvas-follow-uml-v1.refinement.txt) and a [targeted arrowhead correction](concepts/canvas-follow-uml-v1.arrowheads.txt).

The implementation renders its supported subset deterministically from typed data. Generated concept images establish the visual direction; [overview](screenshots/uml-overview.png) and [class detail](screenshots/uml-data-detail.png) show the actual running application. Sequence diagrams, richer activity semantics, explicit multiplicities, and authoring/interchange are future work.
