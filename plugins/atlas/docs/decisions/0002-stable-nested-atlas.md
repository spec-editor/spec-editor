# 0002: stable nested geometry for the first semantic zoom

Status: implemented initial approach, 17 October 2026.

## Decision

Build one complete nested atlas from the typed UML document in a browser worker. Place aspect regions according to the initial viewport proportions, reserve nested rectangles for the source hierarchy, and recursively pack siblings. Large sibling sets use deterministic ID-range view packages that carry references rather than domain ownership. Fields share the owning class's location and keep their canonical IDs.

The subsequent Implementation refinement groups declared code paths into directories/files and labels records without paths by category. Multiple file occurrences share canonical IDs; these presentation references do not rewrite ontology ownership. The [code map](../code-map.md) records that exception to generic hierarchy grouping. [Connection navigation](../connection-navigation.md) keeps relationship records connected to the selection discoverable independently of spatial culling and the overview edge budget.

Zoom changes which existing objects and compartments are rendered. It never replaces the current graph with a new slice or invokes layout. Open, search, and following a relationship move the camera to existing geometry. Camera, location, selection, and project scope remain independent.

Apply screen-size thresholds, hysteresis, viewport culling, and record-preserving link bundles. Keep context frames and aspect minimap regions while descendants unfold. Bound visible links and disclose the count; full canonical records remain inspectable.

## Reason

The immediate requirement is continuous Figma-style exploration with real nodes appearing and disappearing on zoom. Preallocated geometry supplies stable landmarks and avoids zoom-triggered graph reflow. It also reaches the current project's deep hierarchy without changing IDs or requiring an analytics request on each camera movement.

Rust compiles the software methodology into typed UML semantics before browser layout. The geometry worker handles presentation packing; it does not invent class associations, multiplicities, composition, or behavioral flow. This boundary keeps the renderer replaceable.

## Consequences and limits

This first packer follows hierarchy and ID order. It does not optimize dependency crossings or activity-flow order. Small descendants occupy progressively smaller world coordinates, so the camera supports deep zoom; screen-space typography, strokes, labels, and background spacing stay bounded. Deep UI navigation is covered by real-data browser tests.

Topology-aware local layouts, stable user pins, incremental source reconciliation, cross-boundary destinations, and measured renderer comparisons remain planned. Dagre's existing worker is retained for comparison, but is not the active atlas layout. MSAGL and other layout candidates must demonstrate a better experience while preserving these navigation guarantees.

Source changes currently require a host restart and a new atlas. No frame-rate or physical-tablet performance target has yet been established by this implementation. See [implementation status](../implementation-status.md) for verified behavior and remaining acceptance work.
