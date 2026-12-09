# Structured projection inputs

Snapshot v2 carries only explicit projection inputs; the host does not pre-render diagrams. Full attributes, frontmatter, provenance and body are fetched through `loadElement(id)`. Unknown fields stay in storage and in that detail response, and must be preserved during writes. `snapshot.elements` is the only summary list; `elements[]` joins by `id`. Empty projection/code-location blocks are omitted.

| Location | Input | Behavior when absent |
| --- | --- | --- |
| `EmbeddingElement.projection.operations` | Array of objects with string `name`; each receives an element-local source member id. | No operation compartment. |
| Field `projection.data_type` | String. | Unspecified data type; no guessed SQL/UML type. |
| Field `projection.required`, `projection.unique` | Booleans. | Unspecified; no inferred multiplicity/key. UML uses spec tags, not UML collection uniqueness. |
| Entity `projection.table_name` | String. | Entity's title remains its name. |
| Field `projection.primaryKey`, `projection.foreignKey` | Booleans; host extraction normalizes `frontmatter.er` flags, falling back to legacy `primary_key` / `foreign_key` booleans. | Key state remains unspecified. Field naming is not used to infer keys. |
| Relationship `metadata.er.kind` | Explicit standard relation kind; see Rust `ErRelationship.kind` in generated types. | `references` between known data endpoints becomes association; other unsupported knowledge links stay in Connections. |
| Relationship `metadata.er.sourceMultiplicity`, `targetMultiplicity` | Strings such as `0..1`, `1`, `*`, `2..*`. | Unspecified. Invalid values generate diagnostics, not a guessed glyph. |
| Relationship `metadata.er.sourceRole`, `targetRole` | Strings. | No end-role label. The canonical relationship role is retained separately. |
| Relationship `metadata.er.sourceNavigable`, `targetNavigable` | Booleans. | Navigability remains unspecified. |
| Relationship `metadata.bpmn.condition` | Explicit string annotation shown on sequence-flow labels. Parallel records retain separate metadata/ids while sharing endpoint-pair geometry. | Ordinary unlabeled sequence flow; role/title/prose never becomes a condition. |
| Code artifact `projection.change_request` | Structured object. | No change-request stereotype. Does not trigger storage access. |
| `EmbeddingElement.codeLocations` | Authoritative `CodeLocation[]`: normalized project-relative path, optional line range, origin, inferred, availability (`present`, `missing`, `unverified`). | Empty list means no evidence loaded; implementation keeps explicit non-file categories. Browser compilation uses this supplied list and never checks disk. |

ER ownership uses explicit parent/children and declared `consists_of` records. Ambiguous ownership remains a visible knowledge element and produces a diagnostic. Ownership does not imply UML composition lifetime. Relationship records, metadata, roles and unresolved endpoints remain available even when a notation cannot display them as a standard symbol.

BPMN uses detailed-scenario/step membership and exact declared `next_step` records, with original record ids. It never derives sequence from file order, ids or titles. All declared branches and joins are drawn as ordinary sequence flows, with no branch/join diagnostics and no invented gateways. Hierarchy/presentation packages are navigation structures, not extra domain elements.

Other optional data formats are listed in [data-inventory.md](data-inventory.md). Prepared coverage/traces/work have strict generated contracts in `src/generated/`; they are optional and disabled in the open plugin. The browser always preserves the distinction between no loaded evidence and evidence of a gap.
