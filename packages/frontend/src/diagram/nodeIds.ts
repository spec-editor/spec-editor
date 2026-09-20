/**
 * Map a raw Mermaid SVG `<g id="...">` to a spec-editor element id.
 *
 * The backend renderer (`src/view/renderer.py`) writes element ids into
 * Mermaid source with `-`/`.` replaced by `_` (Mermaid identifiers can't
 * contain `-`), so Mermaid's own SVG output re-wraps that sanitized name
 * with a diagram-type-specific prefix and a trailing per-node index:
 *
 *   - flowchart / graph:  `flowchart-<ID_WITH_UNDERSCORES>-<n>`
 *     (`_build_graph`, `_build_flowchart` — id itself is the node name)
 *   - class diagram:      `classId-<ID_WITH_UNDERSCORES>-<n>`
 *     (`_build_class_diagram` uses the sanitized element id as class name)
 *   - ER diagram:         `entity-<NAME>-<n>`
 *     (`_build_er_diagram` uses the sanitized *title*, not the id, as the
 *     entity name — this only round-trips back to an id when the element
 *     has no distinct title, i.e. title falls back to id. Real titles are
 *     NOT recoverable from the SVG id alone; this is a backend/renderer
 *     asymmetry, not something fixable from the frontend.)
 *   - state / sequence / other diagram types: nodes are not reliably
 *     one-per-element (state diagrams group by *status*, not by element),
 *     so no dedicated pattern is attempted — the generic fallback below is
 *     the best that can be done, and returning `null` is the expected,
 *     correct outcome for most of their nodes.
 *
 * `svgNodeToElementId` tries the flowchart/classId/entity patterns, then a
 * generic prefix-strip + `_`→`-` restore, and finally falls back to a
 * case-insensitive match against the known element ids passed in (from
 * `list_all_elements`). It deliberately returns `null` — never throws —
 * for anything that isn't a real, known element (Mermaid's own internal
 * ids for edges, clusters, and the top-level diagram container).
 */

const FLOWCHART_RE = /^flowchart-(.+)-\d+$/;
const CLASS_RE = /^classId-(.+)-\d+$/;
const ENTITY_RE = /^entity-(.+)-\d+$/;

// Mermaid's own internal ids — never element nodes. Matched up front so
// they're rejected before any pattern below gets a chance to produce a
// spurious candidate.
const NON_ELEMENT_RE = /^(mermaid-|cluster|edge|edgePath|edgeLabel|L-|root$)/i;

/** Strip a known Mermaid shape prefix and/or a trailing `-<n>` node index. */
function genericStrip(gId: string): string {
  return gId
    .replace(/^(flowchart-|classId-|entity-|state-|node-|actor-?)/i, "")
    .replace(/-\d+$/, "");
}

function normalizeSet(knownIds: Iterable<string>): Set<string> {
  return knownIds instanceof Set ? knownIds : new Set(knownIds);
}

/**
 * Resolve a raw SVG group id to a known element id, or `null` if it isn't
 * one (an unmapped/unknown node — callers should ignore it, not throw).
 */
export function svgNodeToElementId(
  gId: string | null | undefined,
  knownIds: Iterable<string>,
): string | null {
  if (!gId) return null;
  if (NON_ELEMENT_RE.test(gId)) return null;

  const ids = normalizeSet(knownIds);

  const candidates: string[] = [];
  const flowchartMatch = gId.match(FLOWCHART_RE);
  if (flowchartMatch) candidates.push(flowchartMatch[1]);
  const classMatch = gId.match(CLASS_RE);
  if (classMatch) candidates.push(classMatch[1]);
  const entityMatch = gId.match(ENTITY_RE);
  if (entityMatch) candidates.push(entityMatch[1]);
  // Generic fallback: strip a recognized prefix and/or trailing index,
  // then fall through to the same `_`→`-` restore as everything else.
  candidates.push(genericStrip(gId));
  // Last resort: the id might already be a bare element id (no prefix at
  // all — e.g. a diagram type that ids nodes directly).
  candidates.push(gId);

  // Exact, case-sensitive match first — cheap and unambiguous.
  for (const raw of candidates) {
    if (!raw) continue;
    const restored = raw.replace(/_/g, "-");
    if (ids.has(restored)) return restored;
  }

  // Case-insensitive match against known element ids, last resort (covers
  // ER's title-based names when they happen to match an id loosely, and
  // any casing drift Mermaid introduces).
  for (const raw of candidates) {
    if (!raw) continue;
    const restored = raw.replace(/_/g, "-").toLowerCase();
    for (const known of ids) {
      if (known.toLowerCase() === restored) return known;
    }
  }

  return null;
}
