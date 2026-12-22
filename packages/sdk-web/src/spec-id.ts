/**
 * The `data-spec-id` markup contract: walking up from a hovered DOM node to
 * the nearest annotated carrier.
 *
 * @implements WID-031 — "in capture mode hovering highlights the nearest
 * element carrying `data-spec-id` and shows its element id". The walk-up
 * lives here, shared, so the outline, the id badge and the recorded
 * `element.spec_id` can never disagree about which element was picked.
 */
import type { ElementLike } from "./dom-types.ts";

export const SPEC_ID_ATTR = "data-spec-id";
/** Convention decided by the owner: screen roots are annotated `SCR-...`. */
export const SCREEN_ID_PREFIX = "SCR-";

function getSpecId(el: ElementLike): string | null {
  const v = el.getAttribute ? el.getAttribute(SPEC_ID_ATTR) : null;
  return v && v.trim() ? v.trim() : null;
}

/** An annotated element together with the id it carries. */
export interface SpecElement {
  element: ElementLike;
  specId: string;
}

/**
 * The nearest element carrying `data-spec-id` walking up from `el` (self
 * included), together with its id — `null` when nothing on the path is
 * annotated.
 *
 * Select mode highlights *this* element rather than whatever raw node the
 * cursor happens to be over, so the outline and the id badge always agree
 * with the `element.spec_id` a capture on it would record.
 */
export function closestSpecElement(el: ElementLike): SpecElement | null {
  let node: ElementLike | null | undefined = el;
  while (node) {
    const id = getSpecId(node);
    if (id) return { element: node, specId: id };
    node = node.parentElement ?? null;
  }
  return null;
}

/**
 * Default `specId()` resolver: closest annotated ancestor (self included),
 * i.e. the nearest element carrying `data-spec-id` walking up from `el`.
 */
export function closestSpecId(el: ElementLike): string | null {
  return closestSpecElement(el)?.specId ?? null;
}

/**
 * Resolves `element.spec_id`: the closest annotated ancestor of the clicked
 * element, using the user-supplied `specId()` hook when provided, falling
 * back to {@link closestSpecId}.
 */
export function resolveElementSpecId(
  el: ElementLike,
  customSpecId?: (el: ElementLike) => string | null,
): string | null {
  if (customSpecId) {
    try {
      return customSpecId(el as never) ?? null;
    } catch {
      return null;
    }
  }
  return closestSpecId(el);
}

/**
 * Resolves `screen.spec_id` with two documented rules, applied in order:
 *
 *  1. The closest annotated ancestor whose id starts with the screen prefix
 *     (`SCR-`) — the common case once the product follows the convention.
 *  2. Otherwise, the topmost (outermost / closest to the document root)
 *     annotated ancestor found while climbing from `el` — a best-effort
 *     fallback for pages that have not marked an explicit `SCR-*` root yet.
 */
export function resolveScreenSpecId(el: ElementLike): string | null {
  let node: ElementLike | null | undefined = el;
  let topmost: string | null = null;

  while (node) {
    const id = getSpecId(node);
    if (id) {
      if (id.startsWith(SCREEN_ID_PREFIX)) {
        return id; // rule 1: explicit screen id wins immediately
      }
      topmost = id; // rule 2: keep overwriting so the last one found is the topmost
    }
    node = node.parentElement ?? null;
  }

  return topmost;
}
