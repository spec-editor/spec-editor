/**
 * Pure data types for the graph canvas foundation.
 *
 * These types describe the graph model independently of React Flow or any
 * rendering concern, so `model.ts` / `health.ts` / `filters.ts` / `layout.ts`
 * can be unit tested without a DOM.
 */

/** Health classification for a node, derived from open bugs and coverage. */
export type HealthStatus =
  | "ok"
  | "violated"
  | "affected"
  | "hole"
  | "bug"
  | "deprecated";

/** A single relationship entry as returned by `list_all_elements`. */
export interface RelationshipEntry {
  role: string;
  target: string;
}

/**
 * Shape of one entry in `list_all_elements`'s `elements` array (MCP tool).
 * `relationships` uses `unknown` as the JSON boundary value because the MCP
 * payload is untyped JSON; callers should treat entries as
 * `RelationshipEntry[]`.
 */
export interface ElementSummary {
  id: string;
  aspect: string;
  element_type: string;
  title: string;
  status: string;
  parent: string | null;
  children: string[];
  relationships: Record<string, RelationshipEntry[]>;
  derived_from: string[];
  tags: string[];
  attributes?: Record<string, unknown>;
}

/** Per-node data carried by the graph model (no position — that's layout's job). */
export interface GraphNodeData {
  id: string;
  title: string;
  aspect: string;
  element_type: string;
  status: string;
  health: HealthStatus;
  environment?: string | null;
  degree: number;
}

/** Per-edge data: the relationship type and (optional) role label. */
export interface GraphEdgeData {
  relType: string;
  role?: string;
  /**
   * Set on edges synthesized by a Pro-only subgraph builder's fallback
   * (a bug has no `violates` edge yet, so `references`/`derived_from`
   * links are used instead) — rendered dashed in a muted warning color,
   * never present on edges coming straight out of `buildGraph`.
   */
  suspected?: boolean;
}

/** An edge between two existing nodes in the model. */
export interface GraphEdge extends GraphEdgeData {
  id: string;
  source: string;
  target: string;
}

/** An edge whose source or target does not exist among the model's nodes. */
export interface DanglingEdge extends GraphEdgeData {
  source: string;
  target: string;
  /** Which endpoint could not be resolved to a known node. */
  missing: "source" | "target" | "both";
}

/** The full pure graph model: nodes, resolvable edges, and dangling edges. */
export interface GraphModel {
  nodes: GraphNodeData[];
  edges: GraphEdge[];
  dangling: DanglingEdge[];
}
