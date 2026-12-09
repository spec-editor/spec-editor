# Prepared-view contract v1

The prepared-investigation boundary accepts supplied slices, categorical lenses, findings, evidence references, and optional coordinated coverage over the captured canonical graph. Rust defines and validates the wire types in [prepared.rs](../crates/viz-core/src/prepared.rs) and [coverage.rs](../crates/viz-core/src/coverage.rs); TypeScript contracts are generated from them. It performs structural validation, while semantic findings remain supplied by the producer.

## Try the implemented workflow

Open **Prepared views** in the top bar. **Feedback scenario context** loads 11 canonical elements and the current capture's relationships between them. **Runtime review sample** loads three elements as a partial slice. **Requirements to code · coverage demo** opens [paired trees and a synchronized matrix](coverage-workspace.md). **Scenario traces and work · demo** opens [exact scenario paths and linked gap/WIP/priority presentations](scenario-investigations.md). Its trace records are real; work conclusions and priorities are illustrative. All examples label their analytical demo results. Examples that cannot resolve against a different project remain unavailable with diagnostics.

The investigation bar exposes scope, completeness, lens, legend, summary, findings, and document export. **Show whole project** removes the membership restriction while retaining the active lens and prepared document. **Apply prepared slice** restores the restriction. **None** disables the lens without changing scope. **Close investigation** clears its document, scope restriction, and lens. Back restores the previous camera, selection, scope, lens, and complete document.

Following an outside-slice destination offers **Open in whole project** or **Keep slice**. Opening explicitly changes scope; one Back restores the source investigation. Search labels outside-slice results. Structural ancestors remain navigable context and do not become eligible members merely by appearing on the map. The inspector continues to expose all captured connected relationship records and marks outside-slice destinations.

## Document fields

| Field | Meaning |
| --- | --- |
| `schemaVersion` | Must be `1`. Unknown fields and unsupported versions are rejected. |
| `id`, `title`, `summary` | Supplied document identity and explanatory text. |
| `projectId`, `sourceRevision` | Exact captured identity. The native adapter uses the canonical source directory as its local project ID. Obtain both from Producer context or the catalog. |
| `requestId` | Optional/null correlation ID retained for an upstream request. |
| `producer` | `name`, `kind` (`fixture` or `external`), and `description`. |
| `scope` | `label`, `description`, `completeness` (`complete` or `partial`), `elementIds`, and `relationshipIds`. Both sets are explicit. |
| `lenses` | Named lenses with `id`, `title`, `description`, state definitions, and supplied annotations. |
| Lens `states` | Unique state `id`, readable `label`, and six-digit hex `color`. These states are specific to that lens. |
| Lens `annotations` | Scoped `elementId`, declared `stateId`, `explanation`, and `evidence` references. At most one annotation per element per lens. |
| `findings` | Unique `id`, `title`, `explanation`, scoped `elementIds`, and `evidence`. These are supplied explanations, without automatic ranking or gap detection. |
| Evidence | `{ "kind": "element", "id": "CA-030" }` or `{ "kind": "relationship", "id": "<exact record ID>" }`. Evidence may refer to captured objects outside the slice. |
| `initialFocus` | Optional/null canonical element in scope. Selects that element; map-only views also focus its geometry. Loading specialized investigations retains the existing map camera. Without initialFocus, trace/work views select their first supplied path/priority item. |
| `coverage` | Optional/null [coverage definition, eligible axes, assessments, mappings, and metric](coverage-workspace.md). Earlier v1 documents without this field remain accepted. |
| `traces` | Optional/null [scenario anchors and exact ordered paths](scenario-investigations.md), including connectivity validation and completeness/freshness. |
| `work` | Optional/null [work lanes, explicit gap/task/question items, blockers, and producer priority order](scenario-investigations.md). |

Scope completeness applies to the producer's declared slice definition. It is separate from the adapter's source capabilities; operation references extracted from Markdown remain not loaded. A complete slice need not represent all neighbors of an element. Empty supplied sets are valid and do not create a gap finding.

Relationship IDs identify exact captured records, including parallel roles. Both endpoints of a scoped relationship must belong to the eligible element set. Membership alone does not add induced relationships: a producer may deliberately supply only one of several parallel records. Unknown IDs, duplicates, inconsistent endpoints/states, empty required text, and invalid evidence are rejected before the map changes. An invalid or stale document is not silently trimmed or rebound to a new revision.

An element without an annotation remains **No supplied annotation**. This differs from an explicit producer state called **Evidence unknown**. Legend counts refer to the prepared member set, even while the whole project is visible. Annotation color and labels do not alter lifecycle status, relationship meaning, coverage, or test results.

## Import and producer context

Under **Import prepared JSON**, choose a JSON file or paste a document, then **Validate and load JSON**. Use **Inspect JSON** or **Download JSON** on a local example to obtain a complete reference payload. **Download view JSON** exports the bound document suitable for the same capture.

**Producer context** and **Download request context** export `PreparedRequestContext`: schema version, captured project/revision, active view ID, selected element/relationship/mapping/trace/work-item IDs, nullable selected trace-hop index, representation (`map`, `coverage`, `traces`, `work`, `priority`, or `gaps`), scope definition, and independent lens ID. A selected matrix cell exports both endpoint IDs even when `selectedMappingIds` is empty. Mapping and canonical relationship IDs are separate. Project scope is `{ "kind": "project" }`; prepared scope is `{ "kind": "prepared", "definition": <PreparedScope> }`. This establishes a boundary for a later producer integration; no LLM or speech provider is called by this increment.

The four checked-in [fixture templates](../fixtures/prepared-views/) contain capture placeholders and explicit element lists. At startup the host binds current identity and exact relationships between listed members. Only this fixture-binding path resolves placeholders; imported documents must already contain real captured identity and record IDs.

## Read-only API

| Endpoint | Result |
| --- | --- |
| `GET /api/prepared` | `PreparedCatalog`: captured identity and local examples, each with a validated document or diagnostics. |
| `POST /api/prepared/validate` | A JSON document; returns `PreparedValidation` with a view and HTTP 200, or diagnostics and HTTP 422. Invalid JSON/transport errors use the host's HTTP error handling. Body limit: 16 MiB. |

Validation and fixture loading do not write source files or persist investigations. A newer load aborts and supersedes the previous validation request. Closing the loader, including Escape, cancels pending work synchronously. The client also checks the document against the map's own captured revision before applying it.

## Projection and verification

Scope indexing runs on explicit scope changes, using existing atlas coordinates. It retains ancestors, folded field owners, and all code-file occurrences. Ancestor counts count canonical IDs once. Off-scope objects/fields and unsupplied links do not render as eligible knowledge. Empty aspect regions retain their project landmarks and show zero eligible members. Pan, zoom, selecting an object, and changing lens do not run layout or widen scope.

Lenses annotate the existing UML/BPMN nodes and folded fields. Detailed explanations and evidence are available in the inspector. On a compact process, zoom reveals finer labels while categorical color, canonical selection, and supplied state remain consistent.

Unit and real-data browser checks cover structural validation, parallel records, fields and context owners, multi-file occurrences/counts, independent scope/lens history, complete process flows within scope, JSON/file import/export, stale revisions, late/canceled responses, explicit outside-slice navigation, and camera/layout preservation.

[Paired coverage/matrix views](coverage-workspace.md), [scenario trace/work investigations](scenario-investigations.md), and [voice interaction](voice-interaction.md) are implemented. Optional v1 `narration` supplies a summary and up to eight follow-up questions/utterances; omitted narration remains valid. Supplied traces, WIP, gaps, producer priority order, and voice share selection/history. Voice analytics requests export the exact context and preceding turn identity; transport, prepared semantic grouping/layout hints, richer notation documents, and persistence remain later additions.
