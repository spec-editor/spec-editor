/**
 * Which legend notations occur in a graph model that is on screen right now.
 *
 * @implements REQ-056 — the legend lists only what the displayed data
 * actually uses, and recomputes when filters change. That is only possible if
 * "what is in use" is derived from the model the canvas renders, which is
 * what these pure functions do; the wording and colours stay in
 * `config/ui-presentation.json`. Keys match that config's legend entry keys.
 */
import type { GraphModel } from "./types";

const NAMED_EDGE_KINDS = new Set(["violates", "implements", "tested_by", "parent"]);

/** Keys for the Trace map's legend (node health, node shape, edge type). */
export function traceMapLegendKeys(model: GraphModel): Set<string> {
  const keys = new Set<string>();
  for (const node of model.nodes) {
    keys.add(`health:${node.health}`);
    // `GraphNodeCard` paints a bug node as a red-filled card and every other
    // element as a plain one — two shapes, two legend entries.
    keys.add(node.health === "bug" ? "shape:bug" : "shape:element");
  }
  for (const edge of model.edges) {
    keys.add(NAMED_EDGE_KINDS.has(edge.relType) ? `edge:${edge.relType}` : "edge:other");
  }
  return keys;
}

/** Keys for the org graph's legend (agent health, paused agents, delegation). */
export function orgGraphLegendKeys(model: GraphModel): Set<string> {
  const keys = new Set<string>();
  for (const node of model.nodes) {
    if (node.status === "deprecated") keys.add("agent:paused");
    if (node.health === "affected") keys.add("agent:affected");
    else if (node.health === "bug") keys.add("agent:bug");
    else keys.add("agent:ok");
  }
  if (model.edges.length > 0) keys.add("edge:delegates");
  return keys;
}
