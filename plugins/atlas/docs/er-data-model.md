# ER and UML data model

18 October 2026. The Data Entities methodology declares `default_diagram: er`. The previous implementation mapped entities to generic UML classes, packed them without their topology, and treated most visible connections like dependencies. The atlas now expands a source-mapped logical data model within the same aspect region.

## Notation and semantics

**ER · Crow’s Foot** is the default data presentation; **UML data model** uses class attribute compartments and UML association-end notation. Change it in the canvas Data model control. The change preserves the camera, scope, lens, selection, and layout; Back restores the previous notation. Producer/voice context exports `dataNotation` too.

Crow’s Foot and UML class notation are distinct conventions, with compatible entity/property/association concepts. This implementation does not call Crow’s Foot a UML standard. The [logical data profile](../profiles/logical-er.json) defines the supported mapping and local `entity` stereotype.

| Source or explicit semantics | Presentation |
| --- | --- |
| Entity | Named rectangle with canonical ID; optional declared table name. |
| Uniquely owned field | Selectable attribute in its owner's compartment, retaining the field ID. |
| Field data type | Declared `data_type`, displayed verbatim; `?` means unspecified. |
| Required/optional or value uniqueness | Explicit field flags; no inferred instance multiplicity or primary key. |
| Declared primary/foreign key | PK/FK badge; never inferred from `id`, `target`, a reference, or prose. |
| Entity `references` | Solid data association, keeping exact source type, role, direction, and record identity. |
| Field → another entity reference | Source-mapped association from its owner, with the original field endpoint and a field-row port. |
| Entity/field membership | Attribute compartment; the original records remain in Connections. |
| Reference to an entity's own field | Knowledge reference, not an inferred recursive data association. |
| Other intra-data link | Named knowledge dependency unless supported `er.kind` explicitly declares another meaning. |
| Cross-aspect reference | Existing complete connection dock/browser, with aspect, type, original endpoints and navigation. |

Crow’s Foot terminals render the four declared intervals `0..1`, `1`/`1..1`, `0..*`/`*`, and `1..*`. Other valid bounds, such as `2..5`, use their exact text instead of being rounded to one/many. Missing bounds have no cardinality terminal; the legend discloses their absence. Compact labels and terminals defer until zoom makes them readable.

In UML mode associations are solid, with optional end roles and supplied multiplicities. An open arrow appears only for declared navigability; an explicit non-navigable end has an x. Aggregation/composition require declared classifier semantics and use hollow/filled diamonds at the whole/source end. Generalization uses a hollow triangle toward the general/target classifier. Dependencies use a dashed line and open arrow. Missing association multiplicities do not imply a guessed value. Plain UML association renderers also omit their formerly unconditional arrowheads.

The normative reference is [OMG UML 2.5.1](https://www.omg.org/spec/UML/2.5.1/PDF), sections 9.2.4.2 and 11.5.4 (printed pages 102 and 201–202 for generalization and association notation). Crow’s Foot symbols and attribute conventions follow the [Microsoft Visio notation guide](https://support.microsoft.com/en-gb/visio/create-a-diagram-with-crow-s-foot-database-notation) and [draw.io notation guide](https://www.drawio.com/docs/tutorials/crows-foot-notation/).

## The current source is incomplete as a data schema

The captured project has **14 entities, 36 owned fields, and 13 projected data relationship records**. No field has a structured data type, and no projected association declares domain endpoint multiplicities. Therefore the actual graph displays unspecified types and unadorned associations. It does not manufacture an SQL schema. A field called `id` does not acquire a primary-key badge from its name or Markdown description; deprecated fields stay visibly deprecated.

The methodology's `references: many-to-many` limits knowledge links between specification elements. It is not the instance cardinality of every domain association. Both values are separately exposed in the relationship inspector. Similarly, `consists_of` field ownership is not an assertion of composite object lifetime.

The compiler accounts for 129 intra-data records through compartments or disclosed knowledge references rather than drawing false domain loops. All canonical records remain inspectable. Unowned fields produce diagnostics and retain their knowledge artifacts. Invalid intervals, unsupported kinds, classifier relationships attached to fields, cyclic generalization, and composition bounds allowing multiple simultaneous wholes produce diagnostics; they cannot create misleading standard symbols.

## Structured input for a producer

The Rust `ErDocument` is a separate, revision-bound projection served by `/api/er`; it shares canonical IDs and exact record references with the snapshot/UML/BPMN documents. Source fields use methodology-defined `data_type`, `required`, and `unique` attributes. Optional field `er.primaryKey`/`er.foreignKey` flags (or `primary_key`/`foreign_key`) are read from preserved frontmatter. Declare custom attributes in the source methodology when using them, so the source parser can distinguish them from relationships. This implementation does not edit that methodology or source files.

A relationship entry can supply presentation semantics in its existing metadata, for example:

```yaml
relationships:
  references:
    - target: ENT-002
      role: line_items
      er:
        kind: association
        sourceMultiplicity: "1"
        targetMultiplicity: "0..*"
        sourceRole: order
        targetRole: lines
        targetNavigable: true
```

The multiplicity next to an endpoint counts instances of that endpoint per opposite-end instance. `sourceRole` and `targetRole` are association-end roles, independent of the original knowledge record's `role`. Absence remains unspecified. `er.kind` accepts association, aggregation, composition, generalization, and dependency. Source is the whole for composition/aggregation; target is the general classifier for inheritance. Classifier relationships require entity endpoints. These conventions are explicit so producers need not guess marker orientation.

An analytics provider can prepare these semantics after examining the model/code. The renderer only displays supplied semantics. Prepared-view scope/lenses already apply to this data model; accepting a separately produced ER semantic document through the prepared-view importer remains a future contract extension.

## Layout and interaction

The atlas worker lays out connected entity components with MIT-licensed WebCola stress minimization and rectangle separation constraints. Reciprocal and parallel records contribute one undirected placement constraint per entity pair; every semantic record retains its own connector (identical aliases share geometry). Components above 80 entities use a deterministic Dagre fallback. Unassociated entities occupy a separately labeled shelf, packed beside or below the connected components according to the available aspect ratio. Entities with fields use variable heights; larger sets retain the atlas's semantic groups. Positions and connector geometry remain stable during selection, pan, zoom, scope/lens changes, and notation switching.

A bounded orthogonal visibility-grid router avoids entity interiors and caches routes once per atlas capture. Globally ordered ports, alternate boundary sides, occupied-path penalties, neighboring routing lanes, and a rip-up/reroute pass reduce shared segments and crossings. Field references retain their original row ports. Identical parallel records share geometry while retaining every ID. Routing caches up to 240 distinct routes, considers up to 48 nearby obstacles and 96 nearby occupied segments per route, and verifies the result against all entity rectangles. Each A* candidate has a deterministic 12,000-expansion bound. Up to 16 records use two passes and 16 side candidates; 17–40 records use one pass and four candidates; larger windows use one pass and two candidates. These bounds trade global optimality for predictable worker work; crossings are minimized, not guaranteed absent. Unrouted bundles use a disclosed fallback path. Diagram windows show at most 240 ER bundles, prioritizing the selected endpoint; shown/eligible counts remain visible and complete records stay in Connections.

Screen-space label placement prevents overlapping compact hit areas. Labels that cannot fit defer until zoom; connector paths and the full connection browser remain available. Entity rectangles and routes do not move to accommodate labels. These limits are prototype bounds, not a large-scale performance acceptance result.

## Verification and previews

Rust checks preserve typed attributes, unknown cardinalities, parallel records, original field endpoints, and supported classifier semantics while diagnosing invalid bounds and inheritance. Browser unit checks cover topology, collision-free orthogonal routes, label hit areas, semantic groups, a thousand parallel records sharing one route, exact notation terminals, and notation/history/context independence. Desktop and touch-emulated journeys use the real project for ER structure/navigation and a clearly test-only metadata overlay to verify declared types, keys, Crow’s Foot terminals, and UML end labels. This overlay is not written into the project.

The production audit checks every projected ER record against its canonical endpoints/type/role, verifies missing multiplicities remain unknown, and checks cached routes plus ER/UML navigation. Previews show [the aspect](screenshots/er-overview.png), [entity fields](screenshots/er-entity.png), and [UML mode](screenshots/er-uml.png).

Physical touch hardware and Safari/WebKit remain acceptance work. Rich SQL schema extraction, composite-key groups, association classes, n-ary associations, inheritance set constraints, incremental layout, and a general notation registry are outside this increment.

## Layout review: measured result and isolated entities

The [before/after audit](er-layout-benchmark.json) uses the same captured revision and all 13 exact data relationship records. The old layout/router had 40 geometric crossings or T junctions and 239.16 atlas-world units of shared connector segments. The revised layout has **one crossing, zero shared segments, zero obstacle failures, and no missing records**. This prioritizes separation over shortest total connector length; it is not a claim of globally optimal routing. Geometry is computed once in the worker, not on zoom or selection.

Four entities (ENT-001 through ENT-004) participate in data associations. The other **10 entities have no declared data associations** in this capture; all ten do have cross-aspect knowledge links. Field membership and references to an entity's own fields are represented by compartments, not additional ER associations. For example, ENT-014's prose mentions ENT-009, but its structured relationships declare field ownership rather than that data association. Code/prose suggestions need a producer or model author to establish explicit semantics.

The overview labels both regions. An unassociated entity's inspector explains the missing data associations, reports its canonical cross-aspect records, and exposes field trace navigation. Complete typed Connections remain available. The grouping is a presentation aid, not an assertion of domain ownership or proof that an association should not exist.

Reproduce the source audit with `node tools/check-er-layout.mjs --write` against the running local host. The previous geometry and revision-bound ER input are retained in `fixtures/er-layout-before.json` and `fixtures/er-layout-capture.json`. The tool reports both revisions; compare metrics only when they match. `node tools/benchmark-er-routing.mjs` separately exercises a synthetic 20-entity/30-record cyclic graph. Its latest local run took about 0.8 s with zero shared segments and zero obstacle failures; remaining crossings and larger-scale acceptance are explicitly outstanding.

Updated [ER overview](screenshots/er-overview.png) and [isolation/trace explanation](screenshots/er-unassociated.png) are captures of the production application.
