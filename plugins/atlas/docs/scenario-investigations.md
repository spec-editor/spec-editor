# Scenario traces, gaps, WIP, and priorities

Step 3 of the investigation sequence is implemented. Open **Prepared views → Scenario traces and work · demo**. Five paths use exact captured records around DSC-029, its origin, scenario steps, design, code, and a test record. Five work items demonstrate supplied gaps, WIP, questions, blockers, and priority ordering. Work conclusions and ranks are illustrative, not a project audit.

## Trace interaction

**Scenario traces** displays producer-selected paths with a focused UML diagram. It reuses the existing UML glyphs, stereotypes, aspect colors, and relationship renderer. Arrows keep canonical direction even when a walk traverses a record backward. Flattened hierarchy references appear as labeled dependencies rather than introducing UML composition semantics. Canonical IDs remain visible, with fuller titles revealed at larger scales; unselected edge labels compact into inspectable controls. The inspector retains every type, role, direction, metadata field, and exact source reference.

Select a path to highlight its nodes and records without moving established diagram positions. Replacing a prepared result with the same view/path IDs invalidates old positions when its graph membership or traversal constraints change. **Selected path** and **Paths on this page** explicitly change the diagram window; **Vertical/Horizontal** changes its layout direction. A worker lays out that window. The diagram contains at most 160 canonical nodes and 240 unique relationship records. It reports omitted hops and leaves them reachable through ordered path inspection. Paths paginate in groups of 20; ordered hop inspection also paginates by 20. Repeated elements/records in cyclic walks remain separate hop occurrences.

Each hop shows walk direction, the captured arrow, relationship type/role, both aspects, and cross-aspect status. **Select hop** highlights only its endpoints and record. **Inspect exact record** opens the existing relationship inspector; Back restores the hop. **Open … in map** moves to the canonical atlas element; Back restores the path/hop and representation, with both the atlas and mounted trace camera preserved. The original atlas retains its existing UML/BPMN projections and stable geometry.

A partial or unknown path stops at its last supplied element. The viewer adds no missing endpoint or fabricated continuation. Complete trace status describes completeness under the producer's declared path definition; it is separate from coverage, test execution, and capture completeness. In particular, reaching TC-006 does not imply a passed test.

## Work interaction

**WIP board** uses producer-declared lanes. **Priorities** presents the exact supplied ordering and its explanation. **Gaps** shows only explicitly supplied gap items. Questions with unloaded evidence remain questions. Stale evidence keeps its earlier context visible without becoming a current conclusion.

Cards and the inspector share work-item identity, target canonical IDs, related trace IDs, supplied blockers, and evidence. Follow a trace or blocker, then use Back to restore the originating work item and representation. Opening a target in the atlas uses the existing scope guard and return history. Canonical lifecycle states are unchanged.

Filters cover target IDs/titles, item text, lane, and evidence freshness. They preserve source ranks; a filtered item with producer rank 61 still shows #61. Work pages contain at most 24 cards across the declared lanes. Empty lanes disclose whether no matching item occurs on that page. The inspector pages targets, related traces, blockers, and evidence in groups of 20. These views are read-only; dragging cards or editing task state is not part of this increment.

Filters, paging, diagram preferences, and its camera remain local to a mounted prepared document. Canonical selection, scope, lens, representation, and the document live in navigation history. Durable session restoration remains future work.

## Optional prepared-view v1 fields

Earlier v1 documents remain valid. Rust defines strict additive types in [investigations.rs](../crates/viz-core/src/investigations.rs); TypeScript is generated. See [the fixture payload](../fixtures/prepared-views/scenario-investigation.json).

| Field | Meaning and validation |
| --- | --- |
| `traces` | Optional/null: `title`, `definition`, unique scoped `anchorIds`, and `paths`. Empty sets are valid. |
| Trace path | Unique `id`, `title`, `explanation`, `completeness` (`complete`, `partial`, `unknown`), `evidenceState` (`current`, `stale`, `unloaded`), ordered `elementIds`, exact ordered `relationshipIds`, and `evidence`. |
| Path connectivity | At least one scoped element; at least one declared anchor occurs in each path. Exactly one scoped relationship record connects every consecutive pair, in either direction. Cycles and repeated records are allowed. Unloaded evidence cannot establish a complete trace. |
| `work` | Optional/null: `title`, `definition`, declared `lanes`, `items`, `priorityOrder`, and `priorityDefinition`. Empty work is valid and does not generate a gap. |
| Work lane | Unique nonempty `id`, readable `title`, and `description`. No canonical status mapping is inferred. |
| Work item | Unique `id`, `title`, `explanation`, `kind` (`gap`, `task`, `question`), known `laneId`, `evidenceState`, unique nonempty scoped `elementIds`, known unique `traceIds`, known unique non-self `blockedBy` work-item IDs, and evidence references. |
| Gap evidence | Gap conclusions require supplied evidence and cannot use unloaded evidence. A stale gap remains an earlier supplied finding. The viewer validates references, not the truth of the producer's conclusion. |
| `priorityOrder` | Must contain every work item exactly once. Displayed rank is its supplied position, independent of filters and array/storage order. The viewer computes no priority score. |
| Evidence | Existing captured element/relationship references. They may be outside scope; opening an outside-slice element offers an explicit whole-project action. |

External imports must match the exact captured project and revision; disconnected paths, unknown IDs/lanes/blockers, invalid order, and unknown nested fields are rejected before replacing the active document. Fixture-only `$RECORD:<sourceRef>` placeholders bind an exact unique captured source reference at startup; ambiguity remains invalid. External imports must provide bound record IDs.

Prepared context now exports `selectedTraceIds`, nullable zero-based `selectedTraceHop`, and `selectedWorkItemIds` alongside canonical elements, exact relationships, coverage mapping IDs, scope, lens, and representation. A selected hop exports only its two endpoints and exact record, with its occurrence index preserved even in a cyclic walk; a whole path exports its canonical members and records. Full ordering remains in the prepared document.

If `initialFocus` is supplied, its canonical selection takes precedence. Otherwise a trace view selects its first path, or a work-only view selects its first priority item. Default representation is traces, then coverage, then work, then map according to supplied capabilities. Specialized views retain the atlas camera.

## Verification and remaining work

Semantic unit tests cover cycles, reverse traversal, parallel record identity, disconnected walks, unknown evidence, gap/evidence distinctions, strict nested fields, and producer ordering. Real-project E2E checks cover desktop and touch-emulated Chromium, shared selection/history, exact record navigation, map/camera restoration, JSON rejection, a 65-hop cyclic path, and a 61-item queue. The production smoke tool audits every trace record and refreshes [trace](screenshots/scenario-traces.png), [WIP](screenshots/scenario-work.png), and [priority](screenshots/scenario-priorities.png) previews.

The new renderers load as separate frontend chunks and use existing permissive dependencies. No source writes, path search, task inference, or LLM transport is added. [Voice interaction](voice-interaction.md) now routes through the same navigation actions, including exact trace-hop occurrences and prepared priorities. Physical-device acceptance, broader performance profiling, full code/symbol evidence, live updates, and durable investigations remain planned.
