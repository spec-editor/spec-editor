# Coordinated coverage workspace

Step 2 of the investigation sequence is implemented. Load **Requirements to code · coverage demo** from **Prepared views**. It uses six real requirements, four canonical code artifacts, their source hierarchy, and declared code locations. All five mappings and every assessment are illustrative demo results, not an audit of Spec Editor.

The source tree retains canonical ownership and context ancestors. Code targets appear under declared folders and files; multiple file occurrences select the same canonical element. Objects without code locations have a named fallback group. UML kinds/stereotypes come from the existing compiler. Coverage connectors are supplied analytical mappings, separate from canonical UML relationships.

Selecting a tree leaf or matrix row/column highlights its supplied counterparts. Selecting a cell retains **both endpoint IDs**, including an empty cell. Parallel mappings keep separate IDs and explanations in the evidence inspector, paged in groups of 50 mappings and 20 evidence references. **Both**, **Paired trees**, and **Matrix** change panel arrangement without changing selection, filters, or coverage meaning. Trees scroll, collapse, and paginate in groups of 50 visible rows. The matrix renders at most 12 source rows by eight target columns, with independent paging.

Filters cover source ID/title, source assessment/freshness, and target ID/title/file path. Filters change visible members, not eligible sets or the metric. A hidden selection remains selected and offers **Show selection**. Folder context and parallel mappings never enter the source denominator. Whole-project map scope also leaves the prepared coverage axes unchanged.

**Open … in map** focuses the canonical element in the existing atlas. Back restores the pair, coverage representation, scope, lens, and exact prior camera. **Knowledge map** and **Coverage workspace** switch representations while retaining selection and camera. Panel preferences, filters, collapse state, and paging stay local to the mounted investigation; durable session restoration is planned. Closing details or Escape clears shared selection. Captured relationship evidence opens the existing record inspector.

## Optional prepared-view v1 field

`PreparedView.coverage` is optional/null. Earlier v1 documents remain accepted. Rust owns the strict types in [coverage.rs](../crates/viz-core/src/coverage.rs); the existing validation endpoint returns diagnostics before applying invalid results. See [the complete demo payload](../fixtures/prepared-views/coverage-sample.json).

| Field | Meaning and validation |
| --- | --- |
| `title`, `definition` | Required text defining the supplied investigation. |
| `source`, `target` | Each has a `title` and unique canonical `elementIds`, all within prepared scope. Their direction is explicit and independent of canonical relationship orientation. |
| `assessments` | Exactly one per eligible source: `elementId`, `status`, `evidenceState`, `explanation`, and `evidence`. |
| Assessment `status` | `covered`, `partial`, `gap`, or `unknown`. These are producer conclusions, never inferred from mapping counts. Covered assessments require an evidence reference. |
| `evidenceState` | `current`, `stale`, or `unloaded`. Freshness is supplied by the producer. Unloaded assessments must have unknown status. Stale covered assessments retain the earlier conclusion but do not count as currently covered. |
| `mappings` | Unique `id`, `sourceId`, `targetId`, `label`, `explanation`, `evidenceState`, and `evidence`. Endpoints belong to their respective axes. Parallel mappings have separate IDs; current mappings require evidence. |
| `metric` | `covered`, `eligible`, and required explanatory `definition`. The supported metric is current fully covered source elements / all eligible source elements. Validation checks the supplied numbers against assessments and source membership. Each source counts once. Empty sets display `0 / 0`, without a percentage or gap inference. |
| Evidence | Existing captured element/relationship references, as in prepared-view v1. References may be outside the axes and scope. Mapping IDs are analysis identities and never substitute for canonical relationship IDs. |

An **empty cell** means no supplied mapping. An explicit **gap** is a producer conclusion. **Unknown** means no coverage conclusion; **unloaded** describes evidence not loaded; **stale** describes earlier evidence. Partial coverage can have mappings while leaving obligations unresolved. These states remain separate in the trees, matrix, metric, and inspector.

The demo's two parallel mappings from REQ-001 to CA-001 contribute one covered source. REQ-003 is partial; REQ-002 is an illustrative explicit gap; REQ-004 is unknown; REQ-011 has stale earlier covered evidence; REQ-012 awaits unloaded evidence. The numerator is therefore `1`, with all six eligible sources in the denominator.

No canonical relationship or coverage conclusion is synthesized or written back. External producers must supply the exact captured project/revision. File presence and declared line ranges are metadata, not independent symbol validation or implementation evidence. Full repository/symbol bindings and code revision reconciliation remain later work.

## Verification and limits

Rust checks cover metric consistency, complete assessments, valid membership/evidence, strict nested fields, parallel mappings, and stale/unloaded distinctions. Browser units cover canonical ownership, multi-file appearances, selection/context export, and representation history. Real-project E2E checks exercise desktop and touch-emulated Chromium, including an 80-source/20-target supplied result with bounded rendering. Production smoke checks validate all three fixtures, coordination, empty cells, and returning from a map jump. See [paired trees](screenshots/coverage-paired.png) and [the matrix](screenshots/coverage-matrix.png).

This HTML/SVG renderer uses the existing React stack with no added dependency. Large-scale profiling and physical touch acceptance remain outstanding. Multihop scenario traces, ranked/WIP boards, upstream transport, voice, and live updates remain subsequent work.

Run `node tools/benchmark-coverage.mjs` after building to exercise all captured elements and 10,000 illustrative mappings against the production host. It reports local validation/display latency and bounded DOM counts; it does not measure frame time, memory, or physical-device performance.
