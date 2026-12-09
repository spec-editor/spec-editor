# Canvas navigation and semantic zoom

The primary interaction is a continuous knowledge canvas with navigation inspired by Figma. Users pan, zoom, enter nested regions, select elements, and follow semantic relationships while retaining their position in the project. The active region fills the working viewport; the minimap and navigation history preserve the surrounding project context.

The software concepts below use UML packages, components, artifacts, and appropriate classifier compartments, with explicit relationship semantics. Other domains use suitable notation profiles, such as BPMN for business processes. Navigation stays shared across profiles. See [UML notation](uml-notation.md) for the software mapping and generation prompts, and the [implementation plan](implementation-plan.md) for the notation registry.

## Current continuous atlas

The app now builds a single nested coordinate atlas in a worker when the captured project opens. All canonical elements have a map location, including fields folded into their owning class. The initial aspect grid adapts to viewport proportions; subsequent zoom, pan, selection, Open, and search keep that geometry unchanged. The minimap retains all aspect regions. [Decision 0002](decisions/0002-stable-nested-atlas.md) records this first layout's tradeoffs.

Projected screen size controls actual object visibility. Aspect packages reveal their children at approximately 520 CSS pixels in width; view packages at 240; domain containers at 300. A minimum child width prevents expansion into unreadable content. Class attributes appear at 225 pixels. Lower collapse thresholds (roughly 83% for containers, 190 pixels for attributes) provide hysteresis. These are initial tuning values, rather than semantic boundaries or performance guarantees.

Large sibling sets are recursively grouped into view packages containing at most 24 direct members. Groups carry references, counts, and deterministic ID-range labels. Viewport culling limits expanded descendants to the current area plus a small overscan. Up to 12 overview or 32 detail bundles are drawn; the footer discloses the shown/total count. Raw elements and relationship records remain available through search and the inspector.

Implementation now uses [declared file locations](code-map.md) for directory/file groups, with explicit fallback categories for records lacking a path. Multi-file occurrences share canonical selection. Selecting any element adds a [connection dock](connection-navigation.md): types, direction, and cross-aspect destinations remain reachable when endpoints are outside the viewport. Selected local links are exempt from the overview budget. Inspector filters and pagination change only the record list, preserving map scope and geometry.

React Flow moves the camera independently of the semantic projection, which updates at most 25 times per second. A threshold crossing reveals cached geometry without another layout job. Selection survives hiding, including a field selected within a class compartment. Open/search/follow animate the camera to the existing region and add a return state; camera gestures alone do not add history or change scope.

A click during an animated camera move stops that move at its current position before updating selection. A newer Open/search/follow action or Back supersedes the earlier destination. Requested destinations remain separate from camera feedback, so an old animation cannot overwrite a newer focus or a restored camera. Selection does not trigger another fit or layout.

Detailed scenarios with typed steps reveal a [BPMN process](bpmn-scenarios.md) in their existing frame. Visible sequence flows are independent of parent/task selection and overview edge budgets. Directed geometry is built once in the atlas worker; zoom changes detail and visibility.

The inspector and connection dock have visible × controls. Either control, or Escape, clears selection and closes both panels without moving the camera or adding history. Focus returns to the canvas. Selecting another element or following a destination reopens its inspector. If search text is present, the first Escape dismisses search; a subsequent Escape closes element details.

[Prepared investigations](prepared-view-contract.md) now supply explicit eligible elements/records and independent categorical lenses. Scope filters the existing atlas while retaining ancestor context and canonical counts; it does not repack it. The investigation bar can remove/reapply the slice, change/disable its lens, or close the investigation. Back restores its entire context. Outside-slice destinations offer an explicit whole-project action, with a single Back restoring the source slice. An open prepared-view loader handles Escape by canceling its own pending request.

Pointer wheel/trackpad scroll pans; a physical Ctrl/⌘ plus wheel zooms around the pointer with bounded increments. Native trackpad pinch and two-finger touch pinch retain their centered zoom behavior. Visible Open/Back/zoom controls provide alternatives to double-clicking. Desktop and touch-emulated Chromium journeys verify actual reveal/fold behavior, gesture anchoring, canonical field selection, and navigation. [Voice commands](voice-interaction.md) now share the navigation actions. Physical touch hardware and Safari/WebKit remain acceptance work. The input table below also includes planned controls, including the hand tool.

## Three navigation states

These concept images use one fictional project with 3,200 elements and 18,400 relationships. They demonstrate navigation at different scales, rather than three analytical slices. They were generated with the built-in image tool; the accompanying prompts record each state's intent.

| State | Visible knowledge | User action | Concept and prompt |
| --- | --- | --- | --- |
| Project overview | Eight aspect packages, aggregate counts, nested packages, and dependency summaries. Modules contains 1,600 elements across six groups. | Select Modules, then open Orders. | [Overview image](concepts/canvas-overview-uml-v1.png), [prompt](concepts/canvas-overview-uml-v1.prompt.txt). |
| Enter a large aspect | Orders occupies the viewport. Its 420 elements are grouped into Checkout, Pricing, Payment, and Fulfillment. Checkout exposes six components and an annotation for 122 remaining members. | Select COM-102 and follow its Implementation destination. | [Detail image](concepts/canvas-detail-uml-v1.png), [prompt](concepts/canvas-detail-uml-v1.prompt.txt). |
| Follow a relationship | Implementation becomes the destination. Related operations appear in their source artifact context, alongside grouped symbols. The source component remains a return anchor. | Inspect an operation, open its content, or return to the source. | [Follow image](concepts/canvas-follow-uml-v1.png), [prompt](concepts/canvas-follow-uml-v1.prompt.txt). |

The earlier spatial studies remain available as [overview](concepts/canvas-overview-v1.png), [detail](concepts/canvas-detail-v1.png), and [follow](concepts/canvas-follow-v1.png). The UML variants illustrate the software profile's visual direction.

## Independent navigation state

Camera position and zoom determine what portion of the map is on screen. Location identifies the aspect and nested group currently being explored. Selection identifies the objects whose details and relationships are inspected. Scope determines the eligible knowledge, and a lens highlights supplied analytical properties.

Panning, zooming, selecting, and entering groups preserve scope. An explicit filter or prepared query can change scope, with a visible indicator and a direct way to remove that restriction. The initial project view has the entire project in scope and no scenario focus applied.

## Input behavior

| Input | Behavior |
| --- | --- |
| Click or tap an object | Select it and update the inspector and related-object highlights. |
| Double-click, double-tap, or use Open | Enter the selected group and fit its region in the viewport; reveal an appropriate next level of detail. |
| Drag empty canvas | Pan the camera. |
| Space and drag, or use the hand tool | Pan from anywhere on the canvas. |
| Trackpad scroll or mouse wheel | Pan; a modifier with the wheel zooms around the pointer. Exact bindings remain configurable. |
| Pinch | Zoom around the gesture center. |
| Fit selection or fit project | Move the camera to the selected region or the project overview. |
| Follow a relationship destination | Reveal the destination in its existing map location and remember the source state. |
| Back or a breadcrumb | Restore a previous navigation state or enter an ancestor region. |
| Push to talk | Issue navigation or analytical requests using the current selection, location, and scope. |

Essential actions also have visible controls. Relationship details are reachable through the selected element's inspector, so users do not need to hit thin edges. Domain authoring is a separate future interaction mode.

## Levels of detail

At project scale, show aspect boundaries, total member counts, aggregate group shapes, and a limited number of relationship bundles. At aspect scale, show root elements and prepared groups. Inside a group, reveal readable elements and their local relations. At element scale, reveal attributes, content, or a suitable specialized representation.

The camera moves continuously. Detail changes according to projected size and readability, with a stable transition range to prevent flicker near a threshold. Explicit Open and detail controls remain available alongside zoom. Layout anchors and known group positions should stay stable through detail changes and loading.

Pan and zoom update the camera, culling, labels, and cached detail projections. Expansion or changed source data may trigger constrained reflow of an affected region, using previous positions and pins. Changing notation is a contextual representation action, separate from ordinary zoom. See the [implementation plan](implementation-plan.md) for worker scheduling and layout caching.

Rendering stays bounded by the visible area and useful detail. Groups represent their remaining members with counts, and unloaded detail has an explicit loading state. Unknown analytical evidence remains distinct from content that has not yet loaded.

## Relationships across the viewport boundary

A bundle identifies its relationship meaning, direction, member count, and destination. Selecting it exposes prepared target groups or mappings. A boundary destination can lead to an off-screen aspect or group, as the Implementation marker does in the second concept.

Following a bundle with multiple targets opens their destination grouping or a target chooser. A direct target can be revealed and selected immediately. Destination context remains available, including neighboring elements that are not part of the selected trace.

Back restores the source camera, selection, expanded groups, location, scope, and lens. A source anchor offers a direct return even after the destination element is selected. Minimap navigation changes the camera while preserving the active scope.

## Prepared data required for navigation

The producer supplies stable group identities, nesting, member references, summaries, relationship aggregates, and references for fetching deeper detail. Group counts identify what they count and which revision and scope they summarize. Visual group membership remains separate from domain containment relationships.

Overview navigation should be possible before the user asks an analytical question. Cached groups, search paths, and already supplied mappings support immediate local interaction. Requests for omitted material or new semantic analysis go to the producer with the current context.

Scene state records the camera, location, selection, expanded groups, scope, lens, and source anchor separately. Prepared responses can suggest a destination without discarding that state or resetting the user's map.

## Implementation checks

- The project overview represents thousands of elements through aggregates and visible counts.
- Selecting and entering a group leave the active scope unchanged.
- Pointer and touch zoom preserve the location under the interaction point.
- Search reveals an element's path and retains a route back.
- Following a relationship reveals its destination in context, and Back restores the source view.
- The minimap viewport follows camera movement across aspects.
- Loading or updating a branch preserves established anchors and distinguishes loading from analytical uncertainty.
- Touch and voice navigation use the same state and actions as pointer and keyboard input.
