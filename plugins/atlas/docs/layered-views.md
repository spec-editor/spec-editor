# Layered views of methodology aspects

A layered 3D projection places each aspect's graph on its own plane. Stacking those planes gives a project overview, while separating them and bringing one plane toward the viewer makes its domain notation easier to inspect. The software concepts below use UML. This is an alternative projection of the same knowledge map; selection, scope, canonical IDs, and relationship meaning remain shared with the 2D canvas.

## Current aspect composition

The project [methodology](../../spec-editor2/methodology.yaml) declares eight aspects. The [kernel](../../spec-editor2/data/methodologies/_kernel.yaml) adds Decisions through the [composition logic](../../spec-editor2/src/config/methodology.py). The proposed initial stack follows that declaration order:

| Layer | Aspect ID | Display label |
| --- | --- | --- |
| 1 | sources | Sources |
| 2 | modules | Modules |
| 3 | user_scenarios | Scenarios |
| 4 | user_interface | UI |
| 5 | data_entities | Data entities |
| 6 | non_functional | Non-functional |
| 7 | implementation | Implementation |
| 8 | metrics | Metrics |
| 9 | decisions | Decisions |

The order is a layout choice. The methodology allows relationships across nonadjacent aspects and in different directions, so the stack does not imply a sequential process or relationships between every pair of adjacent layers. Reordering layers changes presentation rather than the model.

## Generated alternatives

| Variant | Intended use | Image and prompt |
| --- | --- | --- |
| Compact cylinder | Inspect the overall aspect structure, layer identities, and a few selected cross-layer mappings. | [Cylinder](concepts/layered-cylinder-v1.png), [prompt](concepts/layered-cylinder-v1.prompt.txt). |
| Exploded layers | Separate context planes and move the active plane outward to read its UML graph while keeping its source position visible. | [Exploded view](concepts/layered-exploded-v1.png), [prompt](concepts/layered-exploded-v1.prompt.txt). |

Both images were created with the built-in image tool. Aspect names and permitted relation types come from the current methodology; the sample class names and graph contents are illustrative. The cylinder and plane surfaces express spatial arrangement, while UML glyphs express the model elements within them.

## Proposed interaction

The compact cylinder is the overview state. Selecting a layer highlights its graph and relevant incoming or outgoing relationship bundles. A spacing control separates the planes. Focus moves the selected plane outward, leaving a ghost footprint at its original position and keeping relationship endpoints attached.

Face on aligns the active plane with the viewer for detailed 2D navigation. Users can then pan, zoom, expand groups, inspect elements, and follow links using the existing canvas rules. Return layer restores the stack pose, spacing, camera, and selection context.

Pan and Orbit are explicit camera tools. This keeps ordinary navigation predictable when moving between 2D and 3D presentations. Touch and voice actions use the same selection and scope state: "focus Data", "show its links to Implementation", and "return to the stack".

## Relationship display

Each aspect retains its own internal graph and local coordinates. Similar horizontal positions on two planes do not themselves assert a relationship. Explicit mappings attach by canonical IDs and can be routed outside the stack to keep inner diagrams readable.

The selected Data example uses permitted incoming relations: Sources to Data through `about`, Implementation to Data through `implements`, and Metrics to Data through `measures`. Context examples include Scenarios to UI through `interacts_with`, Non-functional to Modules through `applies_to`, and Modules to Implementation through `builds`. Decisions remains a layer without an invented inter-aspect relationship.

At overview scale, groups and relationship bundles carry counts or omission indicators. Focusing a plane reveals finer notation detail using the same hierarchy as the 2D canvas. Layer visibility is a view setting; an analytical filter remains a separate, explicit scope action.

Dynamic placement preserves established local coordinates and user anchors. Expansion or updates can reflow an affected group; ordinary zoom changes detail. Layer spacing and ordering are separate presentation constraints, with explicit reversible arrangement controls. The [implementation plan](implementation-plan.md) schedules an early 3D experiment followed by a shared 2D/3D navigation milestone.

## Data and evaluation

Presentation state records aspect IDs, layer order, per-aspect local positions, plane transforms, spacing, visibility, active plane, and camera pose. It remains separate from domain facts and prepared findings.

Compare the alternatives on locating an aspect, reading a graph, identifying the endpoints and direction of a cross-layer relation, opening a destination, and returning to the source. The 3D projection remains under evaluation alongside the existing 2D map.
