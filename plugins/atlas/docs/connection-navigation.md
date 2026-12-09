# Connections remain visible beyond the viewport

Selecting an element opens a connection dock on the canvas and a Connections tab in the inspector. Both use the canonical connected relationship records, including incoming links, parallel roles, self-links, hierarchy, and unresolved endpoints. Spatial culling and the overview's edge budget do not determine whether a connection is discoverable.

## Canvas behavior

The dock groups links by related aspect, direction, type, and UML relationship kind. Each group shows its record count. Cross-aspect groups say **Other aspect**; same-aspect groups remain available below them. Arrows distinguish outgoing and incoming relationships. A group opens a filtered record list; a single-destination group also has a direct Follow control.

Visible groups connect to the selected element through navigation tethers. The dock stays available when the selection folds into a package or moves off screen, with an explicit notice and a Return control. Its list scrolls independently of the map, including on touch devices. The camera reserves space for the dock during explicit search/Open/follow actions, without moving established geometry.

With an element selected, the UML scene draws that element's local connections with visible canonical endpoints. It avoids substituting a large unrelated package for an off-screen destination. The selected local links are exempt from the overview bundle cap. Containment stays represented through nesting, while all containment records remain available in the dock and inspector. These navigation overlays carry source references; they do not add UML relationships or infer new semantics.

Selected local link labels are keyboard-accessible buttons. Overview aggregate labels allow canvas gestures to pass through. Inspecting a link exposes its source records and both endpoints while retaining the source element's connection context. **Browse all** returns to that element's complete connection list.

## Complete record browser

The inspector defaults to Connections; Markdown and attributes are in Content. Records show type, direction, role, endpoint ID/title, related aspect, available code locations, metadata, and source reference. Endpoint buttons follow the existing map location and retain a Back state. Missing endpoints stay visible with navigation disabled.

Filters apply only to the list: direction, related aspect, type, and text matching endpoint IDs/titles, roles, and file paths. Fifty records render per page, with Previous/Next and explicit counts. This replaces the earlier irreversible sixty-record truncation; every captured record is reachable through pagination or search. A self-link counts once. Parallel records retain their identities and roles.

The selected source, source revision, project scope, and atlas coordinates stay unchanged during inspection/filtering. Ordinary selection, pan, and zoom do not start layout or semantic analysis. Operation references extracted from code/text are still marked not loaded; the complete list means all records present in this captured source capability.

## Reference journey

Search `DSC-007`. The recorded example has 18 connected relationship records: 11 outgoing, seven incoming, with 14 crossing aspect boundaries. The dock makes modules, implementation, UI, requirements, and metrics visible as destinations or sources. Select Implementation's `interacts_with` group, follow `CA-010`, inspect its `packages/frontend/nginx.conf` location, and use Back. The [application preview](screenshots/scenario-connections.png) records this experience.

Real-project browser tests compare the displayed record IDs with the snapshot, exercise incoming and outgoing cross-aspect navigation, reach records beyond the former sixty-record limit, inspect canvas link labels, and verify touch scrolling without camera movement. Physical-device and Safari/WebKit evaluation remain outstanding.
