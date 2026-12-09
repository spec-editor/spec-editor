/**
 * Levels with drill-down, breadcrumb and address; node state kept across
 * levels with the shared selection, scope and type.
 *
 * @implements COM-1221 — editor drill-down
 * @implements COM-1221 — drill-down node state
 * @implements COM-1224 — drill_into, go_up, breadcrumb and the level address
 * @implements COM-1225 — node state kept across levels
 */
import type { ElementSummary, GraphNodeData } from "./types";

export interface EditorState {
  scope: string | null;
  selected: string | null;
  type: string;
}

/** Collapsed node: child count and worst child health marker. */
export function collapseNode(node: GraphNodeData, elements: ElementSummary[], healthOf: Map<string, string> = new Map()) {
  const kids = elements.filter((e) => e.parent === node.id);
  const order = ["ok", "warn", "error"];
  const worst = kids.reduce((w, k) => Math.max(w, order.indexOf(healthOf.get(k.id) ?? "ok")), 0);
  return { ...node, childCount: kids.length, childHealth: order[worst] };
}

/** Breadcrumb from the root to `scope`. */
export function breadcrumb(elements: ElementSummary[], scope: string | null): ElementSummary[] {
  const byId = new Map(elements.map((e) => [e.id, e]));
  const path: ElementSummary[] = [];
  for (let el = scope ? byId.get(scope) : undefined; el && path.length < 100; el = el.parent ? byId.get(el.parent) : undefined) {
    path.unshift(el);
  }
  return path;
}

export const drillDown = (s: EditorState, id: string): EditorState => ({ ...s, scope: id, selected: id });
export const drillUp = (s: EditorState, elements: ElementSummary[]): EditorState => {
  const parent = elements.find((e) => e.id === s.scope)?.parent ?? null;
  // The node drilled into was the selection of the parent level.
  return { ...s, scope: parent, selected: s.scope ?? s.selected };
};

/** Address of a level: `#scope/type`. */
export const levelAddress = (s: EditorState): string => `${s.scope ?? ""}/${s.type}`;
export function parseAddress(a: string): { scope: string | null; type: string } {
  const [scope, type] = a.replace(/^#/, "").split("/");
  return { scope: scope || null, type: type || "graph" };
}

/** Node positions per level, kept so a node keeps identity/position when returning. */
export function keepNodeState(store: Map<string, Record<string, { x: number; y: number }>>, scope: string | null, pos: Record<string, { x: number; y: number }>) {
  store.set(scope ?? "", { ...(store.get(scope ?? "") ?? {}), ...pos });
}
