/**
 * Pure filtering for a `GraphModel`. No React, no DOM.
 *
 * @implements CON-125 — `onlyUncovered` keeps the coverage report's uncovered set.
 */
import type { GraphModel } from "./types";

export interface NeighborhoodSpec {
  id: string;
  depth: number;
}

export interface FilterOptions {
  aspects?: Set<string>;
  relTypes?: Set<string>;
  search?: string;
  onlyUnhealthy?: boolean;
  /** CON-125: ids of the coverage report's uncovered set; keeps only those. */
  onlyUncovered?: ReadonlySet<string>;
  neighborhoodOf?: NeighborhoodSpec;
}

/**
 * Filter a graph model down to the nodes/edges matching `opts`.
 *
 * Node-level filters (`aspects`, `search`, `onlyUnhealthy`, `onlyUncovered`,
 * `neighborhoodOf`) are applied progressively (each narrows the previous
 * result — i.e. AND semantics). `neighborhoodOf` expands from the full,
 * unfiltered edge set (so structural distance ignores `relTypes`), then the
 * result is intersected with the other node filters. Edges are kept only
 * when both endpoints survive node filtering, and further narrowed by
 * `relTypes` if given.
 */
export function applyFilters(
  model: GraphModel,
  opts: FilterOptions = {},
): GraphModel {
  const nodeById = new Map(model.nodes.map((n) => [n.id, n]));
  let keep = new Set(model.nodes.map((n) => n.id));

  if (opts.aspects && opts.aspects.size > 0) {
    const aspects = opts.aspects;
    keep = new Set(
      [...keep].filter((id) => aspects.has(nodeById.get(id)!.aspect)),
    );
  }

  if (opts.search && opts.search.trim().length > 0) {
    const q = opts.search.trim().toLowerCase();
    keep = new Set(
      [...keep].filter((id) => {
        const n = nodeById.get(id)!;
        return (
          n.id.toLowerCase().includes(q) || n.title.toLowerCase().includes(q)
        );
      }),
    );
  }

  if (opts.onlyUnhealthy) {
    keep = new Set(
      [...keep].filter((id) => nodeById.get(id)!.health !== "ok"),
    );
  }

  if (opts.onlyUncovered) {
    const uncovered = opts.onlyUncovered;
    keep = new Set([...keep].filter((id) => uncovered.has(id)));
  }

  if (opts.neighborhoodOf) {
    const { id: originId, depth } = opts.neighborhoodOf;
    if (!nodeById.has(originId) || depth < 0) {
      keep = new Set();
    } else {
      const adjacency = new Map<string, Set<string>>();
      for (const e of model.edges) {
        if (!adjacency.has(e.source)) adjacency.set(e.source, new Set());
        if (!adjacency.has(e.target)) adjacency.set(e.target, new Set());
        adjacency.get(e.source)!.add(e.target);
        adjacency.get(e.target)!.add(e.source);
      }

      const visited = new Set<string>([originId]);
      let frontier = new Set<string>([originId]);
      for (let d = 0; d < depth && frontier.size > 0; d++) {
        const next = new Set<string>();
        for (const nid of frontier) {
          for (const neighbor of adjacency.get(nid) ?? []) {
            if (!visited.has(neighbor)) {
              visited.add(neighbor);
              next.add(neighbor);
            }
          }
        }
        frontier = next;
      }

      keep = new Set([...keep].filter((id) => visited.has(id)));
    }
  }

  let edges = model.edges.filter(
    (e) => keep.has(e.source) && keep.has(e.target),
  );
  if (opts.relTypes && opts.relTypes.size > 0) {
    const relTypes = opts.relTypes;
    edges = edges.filter((e) => relTypes.has(e.relType));
  }

  const nodes = model.nodes.filter((n) => keep.has(n.id));
  const dangling = model.dangling.filter(
    (d) => keep.has(d.source) || keep.has(d.target),
  );

  return { nodes, edges, dangling };
}
