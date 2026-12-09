/**
 * Layout engine abstraction. The default implementation (`DagreLayout`) runs
 * dagre on the main thread — deliberately no web worker, since the VS Code
 * webview CSP (`script-src` limited to the webview origin + jsdelivr) makes
 * worker scripts unreliable to load. Kept behind `LayoutEngine` so a future
 * engine (e.g. elkjs, once CSP allows it) can be swapped in without touching
 * callers.
 */
import * as dagre from "@dagrejs/dagre";
import { HIERARCHY_REL_TYPE } from "./model";
import type { GraphModel, GraphNodeData } from "./types";

export interface Point {
  x: number;
  y: number;
}

export interface LayoutOptions {
  /** "LR" (left-to-right, default — matches requirement→impl→test flow) or "TB". */
  direction?: "LR" | "TB" | "RL" | "BT";
  nodeWidth?: number;
  nodeHeight?: number;
  /** Spacing between ranks (along the flow direction). */
  ranksep?: number;
  /** Spacing between nodes within the same rank. */
  nodesep?: number;
  /** Per-node size; overrides `nodeWidth`/`nodeHeight` (e.g. entity cards sized by row count). */
  nodeSize?: (node: GraphNodeData) => { width: number; height: number };
  /** Swim-lane layout: lane per node, rank (x) follows edge flow. */
  laneLayout?: LaneLayoutOptions;
}

export interface LaneLayoutOptions {
  /** Lane key of a node; nodes without one go to the last lane. */
  laneOf: (node: GraphNodeData) => string | undefined;
  /** Gap between lanes (default 40). */
  laneGap?: number;
  /** Gap between ranks (default 90). */
  rankGap?: number;
  /** Lanes collapse (header row only) when there are more than this many (default 8). */
  maxLanes?: number;
}

/** Header of one lane band: `key` is "" for the unassigned band. */
export interface LaneHeader {
  key: string;
  y: number;
  height: number;
  collapsed: boolean;
  unassigned: boolean;
}

export const DEFAULT_MAX_LANES = 8;
export const LANE_HEADER_HEIGHT = 28;

export interface LayoutEngine {
  layout(model: GraphModel, opts?: LayoutOptions): Promise<Map<string, Point>>;
}

export const DEFAULT_NODE_WIDTH = 220;
export const DEFAULT_NODE_HEIGHT = 56;

const DEFAULT_OPTIONS: Required<Omit<LayoutOptions, "direction" | "nodeSize" | "laneLayout">> & {
  direction: NonNullable<LayoutOptions["direction"]>;
} = {
  direction: "LR",
  nodeWidth: DEFAULT_NODE_WIDTH,
  nodeHeight: DEFAULT_NODE_HEIGHT,
  ranksep: 90,
  nodesep: 36,
};

/**
 * Grid fallback shared by every `LayoutEngine`: when a filtered model has no
 * edges at all (e.g. "Only holes" — coverage holes are, by definition,
 * unconnected), a rank-based layout degenerates into a single column (dagre)
 * or an arbitrary scatter. Instead, group nodes by aspect (stable id order
 * within each group — no header row, "group order" is the grouping) and lay
 * them out in a fixed-width grid, `perRow` nodes per row.
 */
export function gridFallbackLayout(
  nodes: GraphNodeData[],
  opts: {
    nodeWidth?: number;
    nodeHeight?: number;
    columnGap?: number;
    rowGap?: number;
    perRow?: number;
  } = {},
): Map<string, Point> {
  const nodeWidth = opts.nodeWidth ?? DEFAULT_NODE_WIDTH;
  const nodeHeight = opts.nodeHeight ?? DEFAULT_NODE_HEIGHT;
  const columnGap = opts.columnGap ?? 60;
  const rowGap = opts.rowGap ?? 40;
  const perRow = opts.perRow ?? 6;

  const ordered = [...nodes].sort((a, b) => {
    if (a.aspect !== b.aspect) return a.aspect.localeCompare(b.aspect);
    return a.id.localeCompare(b.id);
  });

  const positions = new Map<string, Point>();
  ordered.forEach((node, i) => {
    const col = i % perRow;
    const row = Math.floor(i / perRow);
    positions.set(node.id, {
      x: col * (nodeWidth + columnGap),
      y: row * (nodeHeight + rowGap),
    });
  });
  return positions;
}

/**
 * Swim-lane layout: one horizontal lane per lane key (first-seen order),
 * x by longest-path rank along edges (cycles are cut by a bounded relaxation),
 * y by lane. Lane height fits its tallest node. Node centres, like dagre.
 */
export function computeLaneLayout(
  model: GraphModel,
  lanes: LaneLayoutOptions,
  sizeOf: (node: GraphNodeData) => { width: number; height: number },
): Map<string, Point> {
  return computeLaneBands(model, lanes, sizeOf).positions;
}

/** @implements COM-1107 — lane bands with headers, unassigned band, collapse above `maxLanes`. */
export function computeLaneBands(
  model: GraphModel,
  lanes: LaneLayoutOptions,
  sizeOf: (node: GraphNodeData) => { width: number; height: number },
): { positions: Map<string, Point>; headers: LaneHeader[] } {
  const laneGap = lanes.laneGap ?? 40;
  const rankGap = lanes.rankGap ?? 90;
  const NONE = "\u0000none";
  const laneKeys: string[] = [];
  const laneOfNode = new Map<string, string>();
  for (const n of model.nodes) {
    const key = lanes.laneOf(n) ?? NONE;
    laneOfNode.set(n.id, key);
    if (!laneKeys.includes(key)) laneKeys.push(key);
  }
  if (laneKeys.includes(NONE)) laneKeys.push(laneKeys.splice(laneKeys.indexOf(NONE), 1)[0]);

  const rank = new Map<string, number>(model.nodes.map((n) => [n.id, 0]));
  for (let pass = 0; pass < model.nodes.length; pass++) {
    let changed = false;
    for (const e of model.edges) {
      if (e.source === e.target || !rank.has(e.source) || !rank.has(e.target)) continue;
      const want = rank.get(e.source)! + 1;
      if (want > rank.get(e.target)! && want < model.nodes.length) {
        rank.set(e.target, want);
        changed = true;
      }
    }
    if (!changed) break;
  }

  const sizes = new Map(model.nodes.map((n) => [n.id, sizeOf(n)]));
  const maxRank = Math.max(0, ...rank.values());
  const rankWidth: number[] = Array(maxRank + 1).fill(0);
  const laneHeight = new Map<string, number>();
  // Nodes that share a lane and a rank stack in one cell, so none hides another.
  const cells = new Map<string, GraphNodeData[]>();
  const cellHeight = (cell: GraphNodeData[]) =>
    cell.reduce((sum, n) => sum + sizes.get(n.id)!.height, 0) + (cell.length - 1) * laneGap;
  for (const n of model.nodes) {
    const r = rank.get(n.id)!;
    rankWidth[r] = Math.max(rankWidth[r], sizes.get(n.id)!.width);
    const k = laneOfNode.get(n.id)!;
    const cellKey = `${k}\u0000${r}`;
    const cell = [...(cells.get(cellKey) ?? []), n];
    cells.set(cellKey, cell);
    laneHeight.set(k, Math.max(laneHeight.get(k) ?? 0, cellHeight(cell)));
  }
  const rankX: number[] = [];
  let x = 0;
  rankWidth.forEach((w, r) => {
    rankX[r] = x + w / 2;
    x += w + rankGap;
  });
  const laneY = new Map<string, number>();
  const headers: LaneHeader[] = [];
  // The unassigned band is not a participant.
  const collapsed = laneKeys.filter((k) => k !== NONE).length > (lanes.maxLanes ?? DEFAULT_MAX_LANES);
  let y = 0;
  for (const k of laneKeys) {
    const h = collapsed ? 0 : laneHeight.get(k)!;
    const top = y;
    y += LANE_HEADER_HEIGHT;
    laneY.set(k, y + h / 2);
    headers.push({
      key: k === NONE ? "" : k,
      y: top + LANE_HEADER_HEIGHT / 2,
      height: LANE_HEADER_HEIGHT,
      collapsed,
      unassigned: k === NONE,
    });
    y += h + laneGap;
  }

  const positions = new Map<string, Point>();
  for (const cell of cells.values()) {
    const k = laneOfNode.get(cell[0].id)!;
    let top = laneY.get(k)! - (collapsed ? 0 : cellHeight(cell) / 2);
    for (const n of cell) {
      const height = collapsed ? 0 : sizes.get(n.id)!.height;
      positions.set(n.id, { x: rankX[rank.get(n.id)!], y: top + height / 2 });
      if (!collapsed) top += height + laneGap;
    }
  }
  return { positions, headers };
}

/** dagre-based layout engine. Runs synchronously on the main thread. */
export class DagreLayout implements LayoutEngine {
  async layout(
    model: GraphModel,
    opts: LayoutOptions = {},
  ): Promise<Map<string, Point>> {
    const merged = { ...DEFAULT_OPTIONS, ...opts };
    const sizeOf =
      opts.nodeSize ?? (() => ({ width: merged.nodeWidth, height: merged.nodeHeight }));

    if (opts.laneLayout) {
      return computeLaneLayout(model, opts.laneLayout, sizeOf);
    }

    if (model.edges.length === 0) {
      return gridFallbackLayout(model.nodes, {
        nodeWidth: merged.nodeWidth,
        nodeHeight: merged.nodeHeight,
      });
    }

    const g = new dagre.graphlib.Graph();
    g.setGraph({
      rankdir: merged.direction,
      ranksep: merged.ranksep,
      nodesep: merged.nodesep,
      marginx: 24,
      marginy: 24,
    });
    g.setDefaultEdgeLabel(() => ({}));

    for (const node of model.nodes) {
      g.setNode(node.id, sizeOf(node));
    }
    for (const edge of model.edges) {
      // Self-loops and (already deduped) parallel edges are harmless to
      // pass to dagre; it will just stack the ranks sensibly.
      if (edge.source === edge.target) continue;
      g.setEdge(edge.source, edge.target);
    }

    dagre.layout(g);

    const positions = new Map<string, Point>();
    for (const node of model.nodes) {
      const placed = g.node(node.id);
      if (placed) {
        positions.set(node.id, { x: placed.x, y: placed.y });
      }
    }
    return positions;
  }
}

export const defaultLayout: LayoutEngine = new DagreLayout();

// ── Layered layout (Trace Map default) ──────────────────────────────────
//
// dagre's rank assignment scales badly once cross-aspect edges span many
// ranks (see layout.test.ts's perf note), and — worse for readability — a
// generic dagre LR layout on a wide, sparsely-connected trace graph (bugs /
// requirements / implementation / tests / metrics, ~6 different aspects)
// produces a tall, narrow sliver: dagre is free to put unrelated aspects in
// whatever rank order minimizes edge crossings, so it interleaves them
// instead of keeping each aspect in its own readable band.
//
// `LayeredLayout` fixes the column (x) assignment to the aspect group up
// front — sources | requirements | implementation | metrics | other — and
// only uses a barycenter heuristic to choose *vertical* order within each
// column. It deliberately ignores `parent` edges for ordering (hierarchy
// shouldn't dictate trace-map layering) except for one level of "keep a
// child right after its parent" grouping.

/** Left-to-right column groups. The last entry (`aspects: null`) is the
 * catch-all "other" column and is always resolved last, regardless of
 * position in this array. */
const COLUMN_DEFS: ReadonlyArray<{ name: string; aspects: ReadonlySet<string> | null }> = [
  { name: "sources", aspects: new Set(["sources"]) },
  {
    name: "requirements",
    aspects: new Set([
      "modules",
      "user_scenarios",
      "user_interface",
      "data_entities",
      "non_functional",
    ]),
  },
  { name: "implementation", aspects: new Set(["implementation"]) },
  { name: "metrics", aspects: new Set(["metrics"]) },
  { name: "other", aspects: null },
];

const OTHER_COLUMN_INDEX = COLUMN_DEFS.length - 1;

/** Column index (0-based, left→right) for a node's aspect. */
export function columnIndexFor(aspect: string): number {
  for (let i = 0; i < COLUMN_DEFS.length; i++) {
    const def = COLUMN_DEFS[i];
    if (def.aspects && def.aspects.has(aspect)) return i;
  }
  return OTHER_COLUMN_INDEX;
}

export const LAYERED_NODE_WIDTH = 220;
export const LAYERED_COLUMN_GAP = 160;
export const LAYERED_ROW_SPACING = 72;
export const LAYERED_MAX_COLUMN_SIZE = 40;

export interface LayeredLayoutOptions {
  nodeWidth?: number;
  columnGap?: number;
  rowSpacing?: number;
  /** Wrap a column into sub-columns of this many nodes (default 40). */
  maxColumnSize?: number;
}

/** Undirected adjacency (excluding `parent`/self-loop edges) for barycenters. */
function buildNeighborMap(model: GraphModel): Map<string, string[]> {
  const neighbors = new Map<string, string[]>();
  const add = (a: string, b: string) => {
    const list = neighbors.get(a);
    if (list) list.push(b);
    else neighbors.set(a, [b]);
  };
  for (const edge of model.edges) {
    if (edge.relType === HIERARCHY_REL_TYPE) continue;
    if (edge.source === edge.target) continue;
    add(edge.source, edge.target);
    add(edge.target, edge.source);
  }
  return neighbors;
}

function positionMap(order: string[]): Map<string, number> {
  const map = new Map<string, number>();
  order.forEach((id, i) => map.set(id, i));
  return map;
}

/**
 * Reorder `columns[colIdx]` by the barycenter of each node's neighbors that
 * lie in `columns[neighborColIdx]` (using that column's *current* order).
 * Nodes with no such neighbor fall back to the average barycenter of other
 * nodes sharing their aspect (so they cluster with their aspect group
 * instead of drifting to the top/bottom), or — if no node of that aspect has
 * a barycenter either — their original index, so aspect grouping is stable
 * across passes. Final ties break by aspect, then id.
 */
function reorderColumnByBarycenter(
  columns: string[][],
  colIdx: number,
  neighborColIdx: number,
  neighborsOf: Map<string, string[]>,
  nodeById: Map<string, GraphNodeData>,
): void {
  const order = columns[colIdx];
  const originalIndex = positionMap(order);
  const neighborSet = new Set(columns[neighborColIdx]);
  const neighborPos = positionMap(columns[neighborColIdx]);

  const barycenter = new Map<string, number>();
  for (const id of order) {
    const neigh = (neighborsOf.get(id) ?? []).filter((n) => neighborSet.has(n));
    if (neigh.length === 0) continue;
    const sum = neigh.reduce((s, n) => s + neighborPos.get(n)!, 0);
    barycenter.set(id, sum / neigh.length);
  }

  const aspectSums = new Map<string, { total: number; count: number }>();
  for (const id of order) {
    const b = barycenter.get(id);
    if (b === undefined) continue;
    const aspect = nodeById.get(id)!.aspect;
    const acc = aspectSums.get(aspect) ?? { total: 0, count: 0 };
    acc.total += b;
    acc.count += 1;
    aspectSums.set(aspect, acc);
  }
  const aspectFallback = new Map<string, number>();
  for (const [aspect, { total, count }] of aspectSums) {
    aspectFallback.set(aspect, total / count);
  }
  const unknownAspectFallback = new Map<string, number>();

  const sortKeyOf = (id: string): [number, string, string] => {
    let b = barycenter.get(id);
    if (b === undefined) {
      const aspect = nodeById.get(id)!.aspect;
      if (aspectFallback.has(aspect)) {
        b = aspectFallback.get(aspect)!;
      } else {
        if (!unknownAspectFallback.has(aspect)) {
          unknownAspectFallback.set(aspect, originalIndex.get(id)!);
        }
        b = unknownAspectFallback.get(aspect)!;
      }
    }
    return [b, nodeById.get(id)!.aspect, id];
  };

  order.sort((a, b) => {
    const [ba, aspectA, idA] = sortKeyOf(a);
    const [bb, aspectB, idB] = sortKeyOf(b);
    if (ba !== bb) return ba - bb;
    if (aspectA !== aspectB) return aspectA.localeCompare(aspectB);
    return idA.localeCompare(idB);
  });
}

/**
 * One level of parent→child grouping: when both a node and its `parent` are
 * in the same column, move the child to immediately follow the parent
 * (preserving the parent's post-barycenter position). Grandchildren are not
 * recursively re-grouped under their grandparent — "one level of grouping is
 * enough" — but are never dropped; a defensive final pass appends any node
 * left unplaced (e.g. a grandchild whose immediate parent was itself moved).
 */
function groupChildrenAfterParents(
  order: string[],
  model: GraphModel,
  columnOf: Map<string, number>,
  colIdx: number,
): string[] {
  const parentOf = new Map<string, string>();
  for (const edge of model.edges) {
    if (edge.relType !== HIERARCHY_REL_TYPE) continue;
    const parent = edge.source;
    const child = edge.target;
    if (columnOf.get(parent) === colIdx && columnOf.get(child) === colIdx) {
      parentOf.set(child, parent);
    }
  }
  if (parentOf.size === 0) return order;

  const childrenOf = new Map<string, string[]>();
  for (const [child, parent] of parentOf) {
    const list = childrenOf.get(parent);
    if (list) list.push(child);
    else childrenOf.set(parent, [child]);
  }
  const orderIndex = positionMap(order);
  for (const kids of childrenOf.values()) {
    kids.sort((a, b) => orderIndex.get(a)! - orderIndex.get(b)!);
  }

  const result: string[] = [];
  const placed = new Set<string>();
  for (const id of order) {
    if (placed.has(id) || parentOf.has(id)) continue;
    result.push(id);
    placed.add(id);
    for (const kid of childrenOf.get(id) ?? []) {
      if (!placed.has(kid)) {
        result.push(kid);
        placed.add(kid);
      }
    }
  }
  // Defensive: any node not yet placed (e.g. a grandchild — see docblock).
  for (const id of order) {
    if (!placed.has(id)) {
      result.push(id);
      placed.add(id);
    }
  }
  return result;
}

/**
 * Pure, synchronous computation behind `LayeredLayout` — exported
 * separately so tests can assert on column/order structure without going
 * through the `Promise`-wrapped `LayoutEngine` interface.
 */
export function computeLayeredPositions(
  model: GraphModel,
  opts: LayeredLayoutOptions = {},
): Map<string, Point> {
  const nodeWidth = opts.nodeWidth ?? LAYERED_NODE_WIDTH;
  const columnGap = opts.columnGap ?? LAYERED_COLUMN_GAP;
  const rowSpacing = opts.rowSpacing ?? LAYERED_ROW_SPACING;
  const maxColumnSize = opts.maxColumnSize ?? LAYERED_MAX_COLUMN_SIZE;

  if (model.edges.length === 0) {
    return gridFallbackLayout(model.nodes, { nodeWidth });
  }

  const nodeById = new Map(model.nodes.map((n) => [n.id, n]));
  const columnOf = new Map<string, number>();
  for (const node of model.nodes) columnOf.set(node.id, columnIndexFor(node.aspect));

  const numColumns = COLUMN_DEFS.length;
  const columns: string[][] = Array.from({ length: numColumns }, () => []);
  for (const node of model.nodes) columns[columnOf.get(node.id)!].push(node.id);
  for (const col of columns) {
    col.sort((a, b) => {
      const aspectA = nodeById.get(a)!.aspect;
      const aspectB = nodeById.get(b)!.aspect;
      if (aspectA !== aspectB) return aspectA.localeCompare(aspectB);
      return a.localeCompare(b);
    });
  }

  const neighborsOf = buildNeighborMap(model);

  // Sweep 1: left → right (column 0 has no left neighbor to react to).
  for (let c = 1; c < numColumns; c++) {
    reorderColumnByBarycenter(columns, c, c - 1, neighborsOf, nodeById);
  }
  // Sweep 2: right → left (last column has no right neighbor to react to).
  for (let c = numColumns - 2; c >= 0; c--) {
    reorderColumnByBarycenter(columns, c, c + 1, neighborsOf, nodeById);
  }

  for (let c = 0; c < numColumns; c++) {
    columns[c] = groupChildrenAfterParents(columns[c], model, columnOf, c);
  }

  // Sub-column wrapping: a column with more than `maxColumnSize` nodes wraps
  // into additional slots to its right (so the diagram grows in width, not
  // only height), each holding up to `maxColumnSize` nodes in order.
  const positions = new Map<string, Point>();
  let slot = 0;
  for (let c = 0; c < numColumns; c++) {
    const col = columns[c];
    if (col.length === 0) continue;
    const chunkCount = Math.ceil(col.length / maxColumnSize);
    for (let k = 0; k < chunkCount; k++) {
      const chunk = col.slice(k * maxColumnSize, (k + 1) * maxColumnSize);
      const x = slot * (nodeWidth + columnGap);
      chunk.forEach((id, i) => {
        positions.set(id, { x, y: i * rowSpacing });
      });
      slot++;
    }
  }

  return positions;
}

/**
 * Layered layout engine: fixed left→right columns by aspect group, ordered
 * within each column by cross-column barycenter. Pure and synchronous —
 * wrapped in an already-resolved `Promise` purely to satisfy `LayoutEngine`.
 * See the module docblock above for why this exists instead of just tuning
 * dagre.
 */
export class LayeredLayout implements LayoutEngine {
  layout(model: GraphModel, opts: LayoutOptions = {}): Promise<Map<string, Point>> {
    return Promise.resolve(
      computeLayeredPositions(model, {
        nodeWidth: opts.nodeWidth,
      }),
    );
  }
}

export const layeredLayout: LayoutEngine = new LayeredLayout();
