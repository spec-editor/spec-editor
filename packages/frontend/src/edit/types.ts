/**
 * Pure data types for the web-UI editing feature (task 9.6 — "Editing from
 * the web", design doc `Product/v1-design-and-plan.md` §"Phase 9", defect D6).
 * No React, no DOM, no MCP calls — mirrors `src/diff/types.ts`'s split
 * between wire shapes (this file) and pure logic (`src/edit/model.ts`).
 *
 * These mirror the MCP wire shapes exactly as the *live* server returns them
 * today (`src/agents/tools.py`: `get_methodology_tool`, `write_element_tool`,
 * `read_element`, `search_elements`) — confirmed against a running server,
 * not just the source. One gap worth flagging: `get_methodology_tool` builds
 * each `MethodologyElementType` as `{name, title}` only — it does NOT
 * serialize `ElementTypeDef.attributes` (see `src/config/methodology.py`)
 * even though real `methodology.yaml` files declare them (e.g. `module`:
 * `responsibility`/`technology`). `attributes` below is typed as optional
 * for exactly that reason: `formFieldsFor` (model.ts) degrades gracefully
 * to zero declared-attribute fields against today's server, and picks them
 * up automatically the day that tool is extended. `ElementForm` additionally
 * infers attribute fields from an *existing* element's own `attributes`
 * object (edit mode) and lets the user add new ones by name — see that
 * file's header comment for the full story.
 */

// ── Methodology (get_methodology) ───────────────────────────────────────

/** `AttributeDef.type` in `src/config/methodology.py`. */
export type AttributeType = "string" | "number" | "boolean" | "list" | "object";

export interface AttributeDeclaration {
  name: string;
  type: AttributeType;
  title: string;
}

export interface MethodologyElementType {
  name: string;
  title: string;
  /** Present only if/when `get_methodology_tool` is extended to serialize
   * `ElementTypeDef.attributes` — see this file's header comment. */
  attributes?: AttributeDeclaration[];
}

export interface MethodologyRelationshipType {
  name: string;
  title: string;
  source_aspects: string[];
  target_aspects: string[];
  cardinality?: string;
}

export interface MethodologyAspect {
  name: string;
  title: string;
  default_diagram?: string;
  /** Optional graph-drawing hint (COM-1104). */
  visual?: {
    graph?: {
      nodes?: string[];
      embed?: { child: string; rows: string[] };
      edges?: { rel: string; label?: string }[];
      flow?: string;
      lanes?: string;
      max_lanes?: number;
      layout?: "layered" | "flow" | "er";
    };
  };
  element_types: MethodologyElementType[];
  relationship_types: MethodologyRelationshipType[];
}

export interface MethodologyResult {
  name: string;
  version: string;
  description?: string;
  aspects: MethodologyAspect[];
}

// ── Element status ───────────────────────────────────────────────────────

/** `ElementStatus` enum values (`src/storage/models.py`) — mirrors
 * `STATUS_COLORS`'s keys in `src/styles/theme.ts`. */
export type ElementStatusValue = "draft" | "reviewed" | "tested" | "confirmed" | "deprecated";

export const ELEMENT_STATUSES: readonly ElementStatusValue[] = [
  "draft",
  "reviewed",
  // @implements COM-2397
  "tested",
  "confirmed",
  "deprecated",
];

// ── Relationships (read_element's real wire shape) ───────────────────────

/** One relationship entry — `RelationshipEntry.model_dump()`, annotated
 * with FIE-027's suspect-link state (`annotate_relationships`,
 * `src/storage/relationships.py`) wherever `read_element`/`find_related`
 * return it. The suspect flag/side/date are computed server-side from the
 * stored content-fingerprint snapshots — this UI only displays them, per
 * WID-063, never recomputes them.
 *
 * @implements WID-063 */
export interface RelationshipEntry {
  role: string;
  target: string;
  /** `null`/absent when the link predates FIE-027's snapshot fields and
   * hasn't been lazily initialized yet (FIE-033) — treat as "not suspect". */
  suspect?: boolean | null;
  /** Recorded state of a `violates` link; `fix_verified` once the fix passed verify (REQ-217). */
  state?: string | null;
  changed_side?: "source" | "target" | "both" | null;
  /** Best-effort ISO timestamp of the change that made this link suspect;
   * `null` when the journal has no recorded history for the changed side. */
  changed_at?: string | null;
}

/** `read_element`'s actual `relationships` shape: a dict keyed by
 * relationship type name, each value a list of entries — **not** a flat
 * array. (`components/ElementDetail.tsx` used to assume a flat array via
 * `Array.isArray(el.relationships)`, which is always false for this shape
 * against a real server — every relationship silently failed to render.
 * Fixed as part of this task; see that file's header comment.) */
export type RelationshipsByType = Record<string, RelationshipEntry[]>;

// ── read_element / search_elements element shape ─────────────────────────

/** The subset of `Element.model_dump()` this feature reads/writes. Real
 * fields include more (`provenance`, `covered_by`, ...) — omitted here
 * since nothing in `src/edit/*` touches them. */
export interface EditableElementData {
  id: string;
  aspect: string;
  element_type: string;
  title: string;
  status: ElementStatusValue;
  content: string;
  parent?: string | null;
  children?: string[];
  relationships?: RelationshipsByType;
  derived_from?: string[];
  tags?: string[];
  attributes?: Record<string, unknown>;
  /** Plan projection state (draft / in plan / coding / verifying / released). */
  delivery_state?: string;
  updated_at?: string;
  updated_by?: string;
}

/** `search_elements`'s per-result shape (a subset of `EditableElementData`
 * — used by the parent/derived_from/relationship-target search pickers). */
export interface ElementSearchResult {
  id: string;
  title: string;
  aspect: string;
  element_type: string;
  /** REQ-023 — read to hide deprecated/archived results by default. */
  status?: string;
  archived?: boolean;
  attributes?: Record<string, unknown>;
}

/** The minimal shape `nextIdFor` needs — `list_all_elements`'s per-element
 * shape satisfies this. */
export interface ElementIdish {
  id: string;
  aspect?: string;
  element_type?: string;
}

// ── write_element payload ────────────────────────────────────────────────

/** `write_element`'s params — `derived_from` is in the tool's JSON-schema
 * `required` list (see `src/agents/tools.py`'s `write_element` `ToolDef`),
 * but the Python handler defaults a missing/omitted one to `[]` (confirmed
 * by reading `write_element_tool`) — so `toWritePayload` always sends the
 * key, but an empty array is fine; nothing here hard-blocks submission on
 * an empty `derived_from`. */
export interface WriteElementPayload {
  intent: "create" | "update";
  aspect: string;
  element_type: string;
  id: string;
  title: string;
  content: string;
  status: ElementStatusValue;
  tags: string[];
  parent?: string;
  derived_from: string[];
  attributes?: Record<string, unknown>;
}

/** `write_element`/`delete_element`/`add_relationship`/`remove_relationship`'s
 * uniform result shape. */
export interface WriteToolResult {
  status: "ok" | "error";
  element_id?: string;
  message?: string;
}

// ── Form model ────────────────────────────────────────────────────────────

/** One editable field in `ElementForm`, as produced by `formFieldsFor` (core
 * fields) plus attribute fields merged in by the component itself (declared,
 * inferred-from-existing, or user-added — see `ElementForm`'s header). */
export type FieldKind =
  | "aspect"
  | "element_type"
  | "id"
  | "title"
  | "status"
  | "tags"
  | "parent"
  | "derived_from"
  | "content"
  | "attribute";

export interface FormField {
  /** Core fields: the `FormValues` key. Attribute fields: the attribute
   * name (a key into `FormValues.attributes`). */
  key: string;
  label: string;
  kind: FieldKind;
  required: boolean;
  /** Only set for `kind === "attribute"`. */
  attributeType?: AttributeType;
}

/** The form's live values. Attribute values are kept in the shape the
 * widget for their type naturally produces: `string` for text/JSON-textarea
 * inputs (number/list/object attribute types included — coerced on
 * blur/submit, see `coerceAttributeValue`), `boolean` for checkboxes. */
export interface FormValues {
  aspect: string;
  element_type: string;
  id: string;
  title: string;
  status: ElementStatusValue;
  tags: string[];
  /** `""` = no parent. */
  parent: string;
  derived_from: string[];
  content: string;
  attributes: Record<string, string | boolean>;
}

/** Field key (core field name, or an attribute name prefixed with
 * `"attributes."`) -> error message. */
export type FormErrors = Record<string, string>;

export interface CoerceResult {
  value: unknown;
  error?: string;
}
