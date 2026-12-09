/**
 * Pure functions for the web-UI editing feature (task 9.6). No React, no
 * DOM, no MCP calls — `components/edit/*` build on these instead of each
 * rolling its own field/validation/id-generation logic, mirroring
 * `src/diff/model.ts`'s split from `components/diff/*`.
 */
import type {
  AttributeType,
  CoerceResult,
  ElementIdish,
  ElementStatusValue,
  FormErrors,
  FormField,
  FormValues,
  MethodologyResult,
  MethodologyRelationshipType,
  WriteElementPayload,
} from "@/edit/types";
import { ELEMENT_STATUSES } from "@/edit/types";

// ── formFieldsFor ────────────────────────────────────────────────────────

/** An id must look like `PREFIX-suffix` — letters (any case run, though the
 * server's own generator always uppercases) then a hyphen then anything
 * that isn't whitespace/another disallowed char. Mirrors the convention
 * every real id in the project follows (`MOD-001`, `SRC-BUG-014`,
 * `HLS-006`, ...). */
export const ID_PATTERN = /^[A-Z]+-[A-Za-z0-9_.-]+$/;

/** Core fields every element form needs, in display order, plus (when the
 * methodology declares them for `elementType`) one field per declared
 * attribute. `methodology`/`aspect`/`elementType` may not line up yet while
 * a create-mode form is still loading — returns just the core fields when
 * the aspect/type isn't found, rather than throwing. */
export function formFieldsFor(
  methodology: MethodologyResult | null | undefined,
  aspect: string,
  elementType: string,
): FormField[] {
  const core: FormField[] = [
    { key: "aspect", label: "Aspect", kind: "aspect", required: true },
    { key: "element_type", label: "Element type", kind: "element_type", required: true },
    { key: "id", label: "ID", kind: "id", required: true },
    { key: "title", label: "Title", kind: "title", required: true },
    { key: "status", label: "Status", kind: "status", required: true },
    { key: "tags", label: "Tags", kind: "tags", required: false },
    { key: "parent", label: "Parent", kind: "parent", required: false },
    { key: "derived_from", label: "Derived from", kind: "derived_from", required: false },
    { key: "content", label: "Description", kind: "content", required: false },
  ];

  const aspectDef = methodology?.aspects.find((a) => a.name === aspect);
  const typeDef = aspectDef?.element_types.find((t) => t.name === elementType);
  const declared = typeDef?.attributes ?? [];

  const attributeFields: FormField[] = declared.map((attr) => ({
    key: attr.name,
    label: attr.title || attr.name,
    kind: "attribute" as const,
    required: false,
    attributeType: attr.type,
  }));

  return [...core, ...attributeFields];
}

// ── coerceAttributeValue ─────────────────────────────────────────────────

/** Best-effort client-side coercion of one attribute's raw form value to
 * the type its declaration (or an inferred/user-picked type) says it
 * should be — mirrors (not replaces) the server's own coercion in
 * `write_element_tool`/`_coerce_attribute_value`; the server is still the
 * final authority and its own rejection message is always surfaced
 * verbatim on top of whatever this catches earlier. */
export function coerceAttributeValue(raw: unknown, type: AttributeType): CoerceResult {
  switch (type) {
    case "string":
      return { value: raw === undefined || raw === null ? "" : String(raw) };

    case "boolean": {
      if (typeof raw === "boolean") return { value: raw };
      if (raw === "true") return { value: true };
      if (raw === "false") return { value: false };
      return { value: undefined, error: "Must be true or false" };
    }

    case "number": {
      const n = typeof raw === "number" ? raw : Number(raw);
      if (raw === "" || raw === undefined || raw === null || Number.isNaN(n)) {
        return { value: undefined, error: "Must be a number" };
      }
      return { value: n };
    }

    case "list": {
      if (Array.isArray(raw)) return { value: raw };
      try {
        const parsed = JSON.parse(String(raw));
        if (!Array.isArray(parsed)) {
          return { value: undefined, error: "Must be a JSON array, e.g. [\"a\", \"b\"]" };
        }
        return { value: parsed };
      } catch {
        return { value: undefined, error: "Must be valid JSON — a list, e.g. [\"a\", \"b\"]" };
      }
    }

    case "object": {
      if (typeof raw === "object" && raw !== null && !Array.isArray(raw)) {
        return { value: raw };
      }
      try {
        const parsed = JSON.parse(String(raw));
        if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
          return { value: undefined, error: 'Must be a JSON object, e.g. {"key": "value"}' };
        }
        return { value: parsed };
      } catch {
        return { value: undefined, error: 'Must be valid JSON — an object, e.g. {"key": "value"}' };
      }
    }

    default:
      return { value: raw };
  }
}

// ── validateForm ─────────────────────────────────────────────────────────

/** Client-side validation before ever calling `write_element` — required
 * core fields, the id pattern, a valid status, and (for any attribute
 * field with a non-empty value) that it coerces cleanly to its declared
 * type. Attribute fields are never *required* here — an unset attribute
 * is simply omitted from the payload (`toWritePayload`); the server
 * decides whether that's acceptable. */
export function validateForm(values: FormValues, fields: readonly FormField[]): FormErrors {
  const errors: FormErrors = {};

  if (!values.aspect.trim()) errors.aspect = "Aspect is required";
  if (!values.element_type.trim()) errors.element_type = "Element type is required";

  const id = values.id.trim();
  if (!id) {
    errors.id = "ID is required";
  } else if (!ID_PATTERN.test(id)) {
    errors.id = "ID must look like PREFIX-suffix (e.g. MOD-001)";
  }

  if (!values.title.trim()) errors.title = "Title is required";

  if (!(ELEMENT_STATUSES as readonly string[]).includes(values.status)) {
    errors.status = `Status must be one of: ${ELEMENT_STATUSES.join(", ")}`;
  }

  for (const field of fields) {
    if (field.kind !== "attribute") continue;
    const raw = values.attributes[field.key];
    if (raw === undefined || raw === "") continue; // optional — omitted, not invalid
    const { error } = coerceAttributeValue(raw, field.attributeType ?? "string");
    if (error) errors[`attributes.${field.key}`] = error;
  }

  return errors;
}

// ── nextIdFor ─────────────────────────────────────────────────────────────

const SPLIT_ID = /^(.+)-(\d+)$/;

/** Fallback prefix when no element of this aspect/type exists yet to infer
 * a convention from — mirrors the server's own `write_element_tool`
 * auto-id heuristic (initials of `element_type`'s words, uppercased;
 * padded out to the type's own first 3 letters if that's under 2 chars),
 * so a first-of-its-kind suggestion here matches what the server would
 * have picked had `id` been left blank. */
function fallbackPrefix(elementType: string): string {
  const words = elementType.replace(/[_-]/g, " ").split(/\s+/).filter(Boolean);
  let prefix = words.map((w) => w[0]).join("").toUpperCase();
  if (prefix.length < 2) prefix = elementType.slice(0, 3).toUpperCase();
  return prefix || "EL";
}

/** Suggest the next id for a new element of `aspect`/`elementType`, from
 * the id prefix convention already in use among existing elements of that
 * same aspect+type (most common `PREFIX-NNN` prefix wins; ties broken
 * alphabetically for determinism) — or the server's own heuristic
 * (`fallbackPrefix`) when there are none yet. The numeric suffix is the
 * highest one found under the winning prefix, plus one, zero-padded to (at
 * least) 3 digits. */
/** @implements REQ-193 */
export function nextIdFor(
  elements: readonly ElementIdish[],
  aspect: string,
  elementType: string,
): string {
  const matching = elements.filter(
    (e) => e.aspect === aspect && e.element_type === elementType,
  );

  const prefixCounts = new Map<string, number>();
  for (const e of matching) {
    const m = SPLIT_ID.exec(e.id);
    if (!m) continue;
    // Subtype ids (`SRC-BUG-703`) count towards their base prefix (`SRC`),
    // so a plain element is never offered a subtype id.
    const prefix = m[1].split("-")[0];
    prefixCounts.set(prefix, (prefixCounts.get(prefix) ?? 0) + 1);
  }

  let prefix: string;
  if (prefixCounts.size > 0) {
    let best: string | null = null;
    let bestCount = -1;
    for (const [p, count] of [...prefixCounts.entries()].sort((a, b) => a[0].localeCompare(b[0]))) {
      if (count > bestCount) {
        best = p;
        bestCount = count;
      }
    }
    prefix = best as string;
  } else {
    prefix = fallbackPrefix(elementType);
  }

  let maxNum = 0;
  for (const e of matching) {
    const m = SPLIT_ID.exec(e.id);
    if (!m || m[1] !== prefix) continue; // plain `PREFIX-NNN` only
    const n = parseInt(m[2], 10);
    if (!Number.isNaN(n) && n > maxNum) maxNum = n;
  }

  const nextNum = maxNum + 1;
  return `${prefix}-${String(nextNum).padStart(3, "0")}`;
}

// ── relationshipTypesFor ─────────────────────────────────────────────────

/** Every relationship type usable from `sourceAspect` — flattened across
 * every aspect's own declaration (the same relationship *name* can be
 * declared more than once, in different aspects, with different
 * `source_aspects`/`target_aspects` — e.g. `consists_of` for `modules` vs.
 * `user_interface` — so this dedupes by `name + target_aspects`, not by
 * name alone). Order: first-seen across `methodology.aspects`. */
export function relationshipTypesFor(
  methodology: MethodologyResult | null | undefined,
  sourceAspect: string,
): MethodologyRelationshipType[] {
  if (!methodology) return [];
  const seen = new Set<string>();
  const result: MethodologyRelationshipType[] = [];
  for (const aspect of methodology.aspects) {
    for (const rt of aspect.relationship_types) {
      if (!rt.source_aspects.includes(sourceAspect)) continue;
      const key = `${rt.name}::${[...rt.target_aspects].sort().join(",")}`;
      if (seen.has(key)) continue;
      seen.add(key);
      result.push(rt);
    }
  }
  return result;
}

// ── toWritePayload ───────────────────────────────────────────────────────

/** Build `write_element`'s call arguments from form state. Attribute
 * fields that are empty or fail to coerce are simply omitted — by the time
 * this is called, `validateForm` should already have blocked submission on
 * any coercion error, but this stays defensive (never sends a value it
 * couldn't make sense of) rather than trusting that invariant. `parent` is
 * omitted entirely (not sent as `""`) when unset. */
export function toWritePayload(
  values: FormValues,
  fields: readonly FormField[],
  intent: "create" | "update" = "create",
): WriteElementPayload {
  const attributes: Record<string, unknown> = {};
  for (const field of fields) {
    if (field.kind !== "attribute") continue;
    const raw = values.attributes[field.key];
    if (raw === undefined || raw === "") continue;
    const { value, error } = coerceAttributeValue(raw, field.attributeType ?? "string");
    if (!error) attributes[field.key] = value;
  }

  const payload: WriteElementPayload = {
    intent,
    aspect: values.aspect,
    element_type: values.element_type,
    id: values.id.trim(),
    title: values.title.trim(),
    content: values.content,
    status: values.status,
    tags: values.tags,
    derived_from: values.derived_from,
  };
  if (values.parent) payload.parent = values.parent;
  if (Object.keys(attributes).length > 0) payload.attributes = attributes;
  return payload;
}

// ── inferAttributeType ───────────────────────────────────────────────────

/** Infer an `AttributeType` from an existing (already-typed, JSON-decoded)
 * attribute value — used by `ElementForm` (edit mode) to build a usable
 * field for an attribute the methodology doesn't declare (today's real gap
 * — see `src/edit/types.ts`'s header) but the element already carries. */
export function inferAttributeType(value: unknown): AttributeType {
  if (typeof value === "boolean") return "boolean";
  if (typeof value === "number") return "number";
  if (Array.isArray(value)) return "list";
  if (typeof value === "object" && value !== null) return "object";
  return "string";
}

/** Render an already-typed attribute value into the string/boolean shape
 * `FormValues.attributes` keeps (see that type's doc comment) — the
 * inverse of `coerceAttributeValue` for populating a form from an existing
 * element. `list`/`object` become pretty-printed JSON text. */
export function attributeValueToFormValue(value: unknown, type: AttributeType): string | boolean {
  if (type === "boolean") return value === true;
  if (value === undefined || value === null) return "";
  if (type === "list" || type === "object") {
    try {
      return JSON.stringify(value, null, 2);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

// ── status helper ─────────────────────────────────────────────────────────

export function isElementStatus(value: string): value is ElementStatusValue {
  return (ELEMENT_STATUSES as readonly string[]).includes(value);
}
