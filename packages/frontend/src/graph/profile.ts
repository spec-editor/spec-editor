/**
 * Graph profile pipeline: derived default profiles.
 *
 * @implements COM-1096
 * @implements COM-1097
 * @implements COM-1105
 */
import { buildGraph } from "./model";
import type {
  ElementSummary,
  GraphEdge,
  GraphModel,
  GraphNodeData,
  GraphRow,
} from "./types";

/** Declarative mapping of one aspect onto the graph canvas. */
export interface GraphProfile {
  id: string;
  aspect: string;
  /** Element types shown as nodes. */
  nodes: string[];
  /** Relationship types sourced in the aspect, shown as edges. */
  edges: string[];
  layout: "layered" | "flow" | "er" | "time" | "radial";
  /** `chart`: counts drawn as a chart in the canvas cell instead of nodes (COM-1223). */
  renderer?: "reactflow" | "chart";
  /** Notation of the shared UmlNodeCard/UmlEdge renderer family (class, er). */
  notation?: "uml-class" | "er-crowsfoot";
  /** Rank direction of the layered layout (default left to right). */
  direction?: "LR" | "TB";
  /** Child element type folded into its parent node as rows. */
  embed?: { child: string; rows: string[] };
  /** Relationship type ordering nodes as a flow; always kept as an edge. */
  flow?: string;
  /** Relationship type whose first target is the swim lane of a node. */
  lanes?: string;
  /** Lanes collapse above this many participants (default 8, COM-1107). */
  maxLanes?: number;
  /** Element types the Editor palette creates (COM-1102). */
  create?: string[];
}

/** One default profile per aspect present in the model, in first-seen order. */
export function deriveProfiles(elements: ElementSummary[]): GraphProfile[] {
  const byAspect = new Map<string, { nodes: Set<string>; edges: Set<string> }>();
  for (const el of elements) {
    let entry = byAspect.get(el.aspect);
    if (!entry) {
      entry = { nodes: new Set(), edges: new Set() };
      byAspect.set(el.aspect, entry);
    }
    entry.nodes.add(el.element_type);
    for (const [relType, targets] of Object.entries(el.relationships ?? {})) {
      if (targets.length > 0) entry.edges.add(relType);
    }
  }
  return [...byAspect].map(([aspect, { nodes, edges }]) => ({
    id: aspect,
    aspect,
    nodes: [...nodes].sort(),
    edges: [...edges].sort(),
    layout: "layered" as const,
  }));
}

/** Row values per element object, so repeated projections read attributes once. */
const rowValuesCache = new WeakMap<ElementSummary, Record<string, unknown>>();

function rowValues(el: ElementSummary, keys: string[]): Record<string, unknown> {
  let values = rowValuesCache.get(el);
  if (!values) {
    values = {};
    for (const key of keys) values[key] = el.attributes?.[key];
    rowValuesCache.set(el, values);
  }
  return values;
}

/**
 * Project a profile onto the element graph pipeline: keep the profile's node
 * types, fold embed children into rows of their parent, keep only profile and
 * flow edges, and lift edges of an embed child to its parent with a row marker.
 * With `scopeId` only that element's children are nodes.
 */
export function applyProfile(
  profile: GraphProfile,
  elements: ElementSummary[],
  scopeId?: string | null,
): GraphModel {
  const embedType = profile.embed?.child;
  const inAspect = elements.filter((el) => el.aspect === profile.aspect);
  // Scope: the children of `scopeId` (the steps of the selected scenario), or
  // every node of the profile when no scope is given (all entities for ER).
  const nodeEls = inAspect.filter(
    (el) => profile.nodes.includes(el.element_type) && (!scopeId || el.parent === scopeId),
  );
  const nodeIds = new Set(nodeEls.map((el) => el.id));

  const nodes = new Map<string, GraphNodeData>();
  for (const el of nodeEls) {
    nodes.set(el.id, {
      id: el.id,
      title: el.title,
      aspect: el.aspect,
      element_type: el.element_type,
      status: el.status,
      health: "ok",
      degree: 0,
      ...(profile.embed ? { rows: [] } : {}),
    });
  }

  // embed child id -> owning node id
  const rowOwner = new Map<string, string>();
  if (profile.embed && embedType) {
    for (const el of inAspect) {
      if (el.element_type !== embedType || !el.parent || !nodeIds.has(el.parent)) continue;
      rowOwner.set(el.id, el.parent);
      const row: GraphRow = {
        id: el.id,
        title: el.title,
        values: rowValues(el, profile.embed.rows),
      };
      nodes.get(el.parent)!.rows!.push(row);
    }
  }

  const keep = new Set([...profile.edges, ...(profile.flow ? [profile.flow] : [])]);
  const edges = new Map<string, GraphEdge>();
  for (const edge of buildGraph(elements).edges) {
    if (!keep.has(edge.relType)) continue;
    const source = rowOwner.get(edge.source) ?? edge.source;
    const target = rowOwner.get(edge.target) ?? edge.target;
    if (!nodes.has(source) || !nodes.has(target) || source === target) continue;
    const lifted = rowOwner.has(edge.source)
      ? edge.source
      : rowOwner.has(edge.target)
        ? edge.target
        : undefined;
    const key = `${source} ${target} ${edge.relType} ${lifted ?? ""}`;
    if (edges.has(key)) continue;
    edges.set(key, {
      ...edge,
      id: `e:${key}`,
      source,
      target,
      ...(lifted ? { rowMarker: lifted } : {}),
    });
    nodes.get(source)!.degree++;
    nodes.get(target)!.degree++;
  }

  // @implements COM-1106 — a node with more than one outgoing flow edge is a gateway, more than one incoming a merge.
  if (profile.flow) {
    const out = new Map<string, number>();
    const inn = new Map<string, number>();
    for (const e of edges.values()) {
      if (e.relType !== profile.flow) continue;
      out.set(e.source, (out.get(e.source) ?? 0) + 1);
      inn.set(e.target, (inn.get(e.target) ?? 0) + 1);
    }
    for (const [id, n] of out) if (n > 1) nodes.get(id)!.gateway = true;
    for (const [id, n] of inn) if (n > 1) nodes.get(id)!.merge = true;
  }

  return { nodes: [...nodes.values()], edges: [...edges.values()], dangling: [] };
}
