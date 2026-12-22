import type { ElementLike } from "./dom-types.ts";

export interface CssPathOptions {
  /** Maximum number of ancestor segments in the path (default 12). */
  maxLevels?: number;
  /** Maximum number of classes per segment (default 2). */
  maxClasses?: number;
}

/**
 * Builds a short, human-readable CSS-ish path for an element: tag name,
 * optional `#id`, up to `maxClasses` classes, and `:nth-child(n)` only when
 * needed to disambiguate between siblings sharing the same tag name.
 *
 * The walk stops as soon as an ancestor with an `id` is reached (an id is
 * assumed unique enough to anchor the path), or after `maxLevels` segments,
 * or when there is no further parent.
 */
export function buildCssPath(el: ElementLike, options: CssPathOptions = {}): string {
  const maxLevels = options.maxLevels ?? 12;
  const maxClasses = options.maxClasses ?? 2;
  const segments: string[] = [];

  let node: ElementLike | null | undefined = el;
  while (node && segments.length < maxLevels) {
    const tag = String(node.tagName || "").toLowerCase();
    const id = node.id ? String(node.id).trim() : "";

    if (id) {
      segments.push(`${tag}#${id}`);
      break; // an id anchors the path; no need to climb further
    }

    let segment = tag;
    const classes = splitClasses(node.className).slice(0, maxClasses);
    if (classes.length > 0) {
      segment += "." + classes.join(".");
    }

    const nth = nthChildAmongSameTag(node);
    if (nth !== null) {
      segment += `:nth-child(${nth})`;
    }

    segments.push(segment);
    node = node.parentElement ?? null;
  }

  return segments.reverse().join(" > ");
}

function splitClasses(className: string | null | undefined): string[] {
  if (!className) return [];
  return String(className)
    .split(/\s+/)
    .map((c) => c.trim())
    .filter(Boolean);
}

/**
 * Returns the 1-based position of `node` among ALL sibling elements (the
 * standard CSS `:nth-child` semantics), but only when there is at least one
 * OTHER sibling with the same tag name — i.e. only when the tag alone would
 * be ambiguous within its parent.
 */
function nthChildAmongSameTag(node: ElementLike): number | null {
  const parent = node.parentElement;
  if (!parent || !parent.children) return null;

  const siblings = Array.from(parent.children as ArrayLike<ElementLike>);
  const tag = String(node.tagName || "").toLowerCase();
  const sameTagCount = siblings.filter((s) => String(s.tagName || "").toLowerCase() === tag).length;
  if (sameTagCount <= 1) return null;

  const index = siblings.indexOf(node);
  return index >= 0 ? index + 1 : null;
}
