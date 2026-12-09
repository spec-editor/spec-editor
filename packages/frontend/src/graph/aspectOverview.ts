/**
 * Pure model of the aspect overview: only top-level elements of the selected
 * aspect (or one node per aspect when none is selected), sized by descendant
 * count, with cross-aspect links bundled into one counted edge per pair.
 *
 * @implements WID-081
 */
import type { ElementSummary, GraphModel, HealthStatus } from "./types";

export const OVERVIEW_MAX_NODES = 60;

export interface OverviewNode {
  id: string;
  label: string;
  /** Descendant count (the node's size). */
  size: number;
  health: HealthStatus;
  /** Element id or aspect name this node stands for; null for "+N more". */
  target: string | null;
  kind: "aspect" | "element" | "more";
  /** WID-086: the aspect has no coverage data; shown as "no data", never as hole. */
  noData?: boolean;
}

export interface OverviewEdge {
  source: string;
  target: string;
  /** Relationship type of the bundled links; one edge per (pair, type). */
  relType: string;
  count: number;
  /** Recorded state of the bundled `violates` links; open and fix_verified bundle apart (REQ-217). */
  state?: string;
}

export interface AspectOverview {
  nodes: OverviewNode[];
  edges: OverviewEdge[];
  hidden: number;
  /** Elements represented before the display limit, including subtree roots. */
  total: number;
  hiddenElements: number;
}

const SEVERITY: HealthStatus[] = ["ok", "deprecated", "affected", "hole", "bug", "violated"];

function worst(a: HealthStatus, b: HealthStatus): HealthStatus {
  return SEVERITY.indexOf(b) > SEVERITY.indexOf(a) ? b : a;
}

/**
 * @implements WID-081
 * Top-level aspect order: the methodology's declared order, Sources first and
 * Implementation last; aspects declared after (or unknown to) it go before it.
 */
export function orderAspects(names: string[], declared: readonly string[]): string[] {
  const rank = (a: string) => {
    if (a === "sources") return -1;
    if (a === "implementation") return 1e9;
    const i = declared.indexOf(a);
    return i < 0 ? 1e8 : i;
  };
  return [...names].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

/**
 * @param scope aspect name (top level of that aspect), null (one node per
 * aspect) or an element id (one level below that element — "expand in place").
 */
export function buildAspectOverview(
  elements: ElementSummary[],
  model: GraphModel,
  scope: { aspect: string | null; parent: string | null },
  noData: ReadonlySet<string> = new Set(),
  declaredOrder: readonly string[] = [],
): AspectOverview {
  const byId = new Map(elements.map((e) => [e.id, e]));
  const health = new Map(model.nodes.map((n) => [n.id, n.health]));
  const kids = new Map<string, string[]>();
  for (const e of elements) {
    if (e.parent && byId.get(e.parent)?.aspect === e.aspect) {
      kids.set(e.parent, [...(kids.get(e.parent) ?? []), e.id]);
    }
  }

  // Descendant count + worst health of the subtree, memoised.
  const memo = new Map<string, { size: number; health: HealthStatus }>();
  const subtree = (id: string): { size: number; health: HealthStatus } => {
    const hit = memo.get(id);
    if (hit) return hit;
    let size = 0;
    let h: HealthStatus = health.get(id) ?? "ok";
    memo.set(id, { size, health: h });
    for (const c of kids.get(id) ?? []) {
      const s = subtree(c);
      size += 1 + s.size;
      h = worst(h, s.health);
    }
    const res = { size, health: h };
    memo.set(id, res);
    return res;
  };

  let nodes: OverviewNode[];
  // Which overview node each element rolls up into, for edge bundling.
  let rollup: (id: string) => string | null;

  if (scope.aspect === null && scope.parent === null) {
    const agg = new Map<string, OverviewNode>();
    const tally = new Map<string, Map<HealthStatus, number>>();
    for (const e of elements) {
      const cur = agg.get(e.aspect) ?? {
        id: e.aspect, label: e.aspect, size: 0, health: "ok" as HealthStatus,
        target: e.aspect, kind: "aspect" as const, noData: noData.has(e.aspect),
      };
      cur.size += 1;
      agg.set(e.aspect, cur);
      const t = tally.get(e.aspect) ?? new Map<HealthStatus, number>();
      const h = health.get(e.id) ?? "ok";
      t.set(h, (t.get(h) ?? 0) + 1);
      tally.set(e.aspect, t);
    }
    // An aspect's colour is its most frequent state, not its worst descendant's.
    for (const [aspect, t] of tally) {
      const node = agg.get(aspect) as OverviewNode;
      node.health = [...t].sort((a, b) => b[1] - a[1] || SEVERITY.indexOf(b[0]) - SEVERITY.indexOf(a[0]))[0][0];
    }
    nodes = orderAspects([...agg.keys()], declaredOrder).map((a) => agg.get(a) as OverviewNode);
    rollup = (id) => byId.get(id)?.aspect ?? null;
  } else {
    const tops =
      scope.parent !== null
        ? kids.get(scope.parent) ?? []
        : elements
            .filter((e) => e.aspect === scope.aspect && (!e.parent || byId.get(e.parent)?.aspect !== e.aspect))
            .map((e) => e.id);
    nodes = tops.map((id) => {
      const s = subtree(id);
      return {
        id, label: `${id} ${byId.get(id)?.title ?? ""}`.trim(), size: s.size,
        health: s.health, target: id, kind: "element" as const,
      };
    });
    nodes.sort((a, b) => b.size - a.size);
    const owner = new Map<string, string>();
    const mark = (top: string, id: string) => {
      owner.set(id, top);
      for (const c of kids.get(id) ?? []) mark(top, c);
    };
    for (const t of tops) mark(t, t);
    rollup = (id) => owner.get(id) ?? byId.get(id)?.aspect ?? null;
  }

  const elementCount = (n: OverviewNode) => n.size + (n.kind === "element" ? 1 : 0);
  const total = nodes.reduce((sum, n) => sum + elementCount(n), 0);
  let hidden = 0;
  let hiddenElements = 0;
  if (nodes.length > OVERVIEW_MAX_NODES) {
    hiddenElements = nodes.slice(OVERVIEW_MAX_NODES).reduce((sum, n) => sum + elementCount(n), 0);
    hidden = nodes.length - OVERVIEW_MAX_NODES;
    nodes = [
      ...nodes.slice(0, OVERVIEW_MAX_NODES),
      { id: "__more__", label: `+${hidden} more`, size: 0, health: "ok", target: null, kind: "more" },
    ];
  }
  const shown = new Set(nodes.map((n) => n.id));

  // @implements REQ-217 -- every recorded violates link is counted, bundled per recorded state.
  const bundled = new Map<string, OverviewEdge>();
  for (const e of model.edges) {
    const s = rollup(e.source);
    const t = rollup(e.target);
    if (!s || !t || s === t || !shown.has(s) || !shown.has(t) || e.relType === "parent") continue;
    const state = e.relType === "violates" && e.state ? e.state : undefined;
    const key = `${s}\u0000${t}\u0000${e.relType}\u0000${state ?? ""}`;
    const cur = bundled.get(key);
    if (cur) cur.count += 1;
    else bundled.set(key, { source: s, target: t, relType: e.relType, count: 1, ...(state ? { state } : {}) });
  }
  return { nodes, edges: [...bundled.values()], hidden, total, hiddenElements };
}
