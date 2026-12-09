# Data inventory

`HostSnapshot` **v2** is generated from Rust in [snapshot.schema.json](snapshot.schema.json) and `src/generated/HostSnapshot.ts`. Its nested renderer-independent `snapshot` remains v1. `snapshot.elements` is the **only summary list**; top-level `elements` joins by id and supplies only optional projection inputs and code locations. Full attributes, frontmatter, provenance and body are excluded from this packet. There is no v1 host compatibility layer.

`notationProfile` is the active data profile, or null for exact-name built-in resolution (unknown methodologies use generic projection). [snapshot.example.json](snapshot.example.json) is a real-model excerpt; its revision belongs to the source capture, while its label identifies it as an excerpt. The full frozen harness packet is generated into ignored `.local/` by a read-only development export, never parsed by embedded Atlas.

| Input | Format and requirement | Consumers |
| --- | --- | --- |
| Model identity, revision, capture diagnostics | Snapshot fields; required. Revision identifies the whole export. No mixed-revision chunks. | All views, stale-write checks, live updates |
| Summaries, hierarchy, tags, statuses | `ElementSummary[]`; required. Canonical ids and declared parent/children retained. | Atlas, all notations, search, traces, editing |
| Relationships | `Relationship[]`; required. Stable record id and source/target/type/origin are required. Empty `role`/`sourceRef`, `{}` metadata and false unresolved may be omitted; their defaults are restored by Rust. Present values and parallel records remain separate. | Atlas, all notations, coverage, traces, editing |
| Effective methodology | Snapshot methodology; required, kernel already merged. Full aspects, element types, common/type attributes (`type`, `required`, `values`), allowed relationship endpoints/cardinality, and visual hints. Unknown extension fields are preserved. | Projection choice, forms, connection rules, creation hierarchy |
| Projection element data | `EmbeddingElement[]`; required for every summary. `{id, projection?, codeLocations?}`. Projection inputs are operations, data_type, required, unique, table_name, change_request and normalized primaryKey/foreignKey booleans; no general source-data bags. | UML properties/operations, ER fields and endpoint semantics |
| Complete element detail | `loadElement(id): Promise<ElementDetail>`; required callback, fetched on selection. Returns the summary plus complete attributes, frontmatter, provenance and text body. Unknown source fields are preserved. No semantics are extracted from prose. | Inspector and editing forms |
| Code-location evidence | `codeLocations: CodeLocation[]` per projection entry; omitted means empty. Relative path, optional line bounds, origin, inferred flag and present/missing/unverified availability. Host checks files; browser never scans the checkout. | Implementation folders/files, UML, evidence navigation |
| Coverage results | Optional `PreparedView.coverage` with eligible axes, exact mappings, assessments, declared completeness/freshness. Contract in prepared-view-contract.md. Absence does not mean a gap. | Prepared coverage extension; the open host matrix uses the separate input below |
| Delivery/work state | Optional `PreparedView.work`, supplied items/order/blockers and exact evidence; no inferred priorities. | Optional work extension |
| Run-time facts | Optional prepared annotations/evidence with source, capture time, observation window and completeness. No run-time loader is required by open Atlas. | Later runtime lenses |
| Prepared views | Optional host `loadPrepared(): PreparedCatalog`; Rust/WASM validates identity, revision, membership and evidence. Empty catalog is the open default. | Optional investigation extension; standalone retains examples |
| Speech settings | Optional `host.speech.settings`: provider, language, browser model URL/hash/runtime module URL. Provider status/transcribe functions use `SpeechStatus`/`SpeechTranscript`; audio is 16 kHz mono PCM WAV. Cloud keys stay exclusively in the host. | Shared search/commands/voice input |
| Layout pins | Optional editing port load/save `{profile,scope,positions:{id:{x,y}}}` in atlas world coordinates. No browser URL/storage coupling. | Editing, stable placement |

The host must preserve the distinction between an absent element-type `parent` declaration (legacy hierarchy inference) and explicit `parent: null` (root type). Exporting every unset Pydantic field as null loses this information; use field-set-aware export. Attribute values are never promoted to relationships or inferred keys/cardinalities.

For Spec Editor's existing tools, use the shared element-list cache once, extract only the listed structured projection inputs, full effective methodology from the authoritative composer, and `read_element` on demand. A dedicated revision-consistent export is preferable to joining independently changing tool responses. The source parser, initialization, servers and agents are never invoked by the embedded module.

Exact software projection keys and their absence semantics are in [projection-inputs.md](projection-inputs.md). No plain-text extraction, independent code scan or unstated analytical source is required by embedded Atlas.

Successful edits and external changes can carry [incremental acknowledgements](patch.schema.json) instead of this packet. Entries are complete replacements keyed by stable ids, with exact relationship additions/removals; a revision mismatch falls back to `loadSnapshot`. Global methodology/profile changes always use a full packet. See [host-api.md](host-api.md) for per-operation return rules.

On the frozen 3,050-element / 15,510-record model, v2 is **6,952,637 bytes raw / 753,812 gzip**, versus 21,728,213 / 2,752,038 for compact v1 JSON. Relationship records are 5,805,516 bytes (~83.5%); ids, nonempty metadata and source references dominate. They remain because they carry identity/evidence. Summaries are 1,017,183 bytes; projection data including locations is 95,429 bytes. See [snapshot-metrics.json](snapshot-metrics.json).

The harness preloads a separate ignored full-attribute/frontmatter/provenance fixture with synthetic bodies into its simulated host. That is harness setup only: the production plugin calls `loadElement` on demand and never fetches `/details.json` or any fixture URL itself.

## Open coverage input (task 5)

Coverage is loaded separately from the lean graph through `AtlasHostApi.loadCoverage(aspect?, signal?)`. It is not projection data, and does not enlarge HostSnapshot v2 or patch acknowledgements. The source tool was inspected read-only; it was never invoked because its journal cache can write. The fixture is hand-built from the tool/report's four-section JSON shape, extended with host-computed acceptance counts in task 6.

| Result field | Shape and preserved meaning |
| --- | --- |
| `dead_paths` | Optional `{elementId: string[]}` missing-file references. Paths are evidence text, not graph nodes. Empty and absent differ. |
| `confirmed_without_implements` | Optional indexer finding over every supported marker form. The report defines implemented as 0 for a listed top-level requirement, 1 otherwise; an absent list is Not loaded. |
| `dangling_implements` | Optional list of references to missing elements, displayed without invented navigation targets. |
| `implements_share` | Optional `{directory: [annotatedFileCount, totalFileCount]}`; nonnegative integer counts with annotated ≤ total. Not an element coverage percentage. |
| `acceptance_counts` | Optional `{elementId: nonnegativeSafeInteger}` from host `element_attributes.acceptance` list lengths. Outside the lean snapshot. Missing map = Not loaded; loaded empty map = zero tested/passed; absent ids in a loaded map default to zero. |
| `error` | Optional tool error; reject the load and retain the previous report. |

The seven-column matrix also uses canonical summary hierarchy/type/status and exact typed `derived_from`, `violates` and `measures` records already present in HostSnapshot. Parallel records count separately and retain their ids. Task 6 supplies acceptance counts separately through loadCoverage, preserving lazy full details. Tested counts subtree elements with a positive count; acceptance passed counts those whose status is confirmed, which Spec Editor defines as implemented, tests passed. When the optional map is omitted, both columns stay **Not loaded**. These are the product rules from confirmed WID-088 and coverageMatrixData.ts, superseding task 5’s conservative interpretation.

The TypeScript adapter returns the existing PreparedCoverage/PreparedView contract and a typed divergence sidecar. It supplies no positive code mappings or covered assessments. The whole-project context retains canonical elements and resolved records for strict validation, leaving unresolved canonical records intact. Model revision changes invalidate the report until reload; the row aspect filter does not restrict map navigation. See [host-api.md](host-api.md#host-coverage-in-the-open-plugin-task-5) for transport, column semantics and lifecycle.
