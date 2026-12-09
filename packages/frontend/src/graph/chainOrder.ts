/**
 * graph/chainOrder.ts — the single step ordering: follows a `next` link chain
 * over a set of nodes. Used by the graph profile flow and by scenarioStepList.
 *
 * @implements COM-1105
 */

/** Orders `nodes` along `next` links: chains start at nodes no sibling points
 * to; nodes not reached (cycles) follow in input order. `next` returns the id
 * (or ids, for a fan-out) of the following node(s); the first target continues
 * the chain, further targets are visited right after it. Targets outside
 * `nodes` are ignored.
 *
 * @implements COM-1106 */
export function chainOrder<T extends { id: string }>(
  nodes: T[],
  next: (n: T) => string | string[] | undefined,
): T[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const nextOf = (n: T): string[] => {
    const t = next(n);
    return (t === undefined ? [] : Array.isArray(t) ? t : [t]).filter((id) => byId.has(id));
  };
  const pointed = new Set(nodes.flatMap(nextOf));
  const ordered: T[] = [];
  const seen = new Set<string>();
  const walk = (cur: T) => {
    if (seen.has(cur.id)) return;
    seen.add(cur.id);
    ordered.push(cur);
    nextOf(cur).forEach((id) => walk(byId.get(id)!));
  };
  nodes.filter((n) => !pointed.has(n.id)).forEach(walk);
  nodes.forEach(walk);
  return ordered;
}
