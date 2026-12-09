/**
 * Single open-defect selector (CON-118): a bug source (`SRC-BUG-*`) that is
 * not deprecated and whose work is not delivered, i.e. its analysis is not
 * accepted yet (no derived element) or at least one derived element is
 * neither confirmed nor deprecated. The health layer, the coverage column
 * and the aspect dashboard all count this set. Pure, no React.
 *
 * @implements CON-118
 */

export const BUG_ID_PREFIX = "SRC-BUG-";
export type DeliveryStage = "analysis" | "plan" | "coding" | "verify";

export interface OpenDefect {
  id: string;
  stage: DeliveryStage;
}

interface DefectNode {
  id: string;
  status: string;
}

const SETTLED = new Set(["confirmed", "deprecated"]);

/**
 * @param nodes all elements
 * @param derivedFrom `[derivedId, sourceId]` pairs
 * @param codingIds optional ids of derived elements already in coding
 */
export function selectOpenDefects(
  nodes: DefectNode[],
  derivedFrom: Array<[string, string]>,
  codingIds: ReadonlySet<string> = new Set(),
): Map<string, OpenDefect> {
  const status = new Map(nodes.map((n) => [n.id, n.status]));
  const derived = new Map<string, string[]>();
  for (const [id, src] of derivedFrom) derived.set(src, [...(derived.get(src) ?? []), id]);

  const open = new Map<string, OpenDefect>();
  for (const n of nodes) {
    if (!n.id.startsWith(BUG_ID_PREFIX) || n.status === "deprecated") continue;
    const ds = derived.get(n.id) ?? [];
    const unsettled = ds.filter((d) => !SETTLED.has(status.get(d) ?? ""));
    if (ds.length > 0 && unsettled.length === 0) continue;
    const stage: DeliveryStage =
      ds.length === 0
        ? "analysis"
        : unsettled.some((d) => status.get(d) === "draft")
          ? unsettled.some((d) => codingIds.has(d)) ? "coding" : "plan"
          : "verify";
    open.set(n.id, { id: n.id, stage });
  }
  return open;
}

/** Tooltip text naming the counted bug sources with their delivery stage. */
export function openDefectsTooltip(ids: string[], open: Map<string, OpenDefect>): string {
  return ids
    .map((id) => (open.has(id) ? `${id} (${open.get(id)!.stage})` : null))
    .filter(Boolean)
    .join(", ");
}
