import type { Snapshot, Relationship } from '../contracts';

export function indexGraph(snapshot: Snapshot) {
  const byId = new Map(snapshot.elements.map(element => [element.id, element]));
  const byAspect = new Map<string, string[]>();
  const children = new Map<string, Set<string>>();
  const parent = new Map<string, string>();
  const outgoing = new Map<string, Relationship[]>();
  const incoming = new Map<string, Relationship[]>();
  const parentClaims = new Map<string, Set<string>>();
  for (const element of snapshot.elements) {
    const members = byAspect.get(element.aspect) ?? [];
    members.push(element.id); byAspect.set(element.aspect, members);
    if (element.parent && byId.has(element.parent)) parent.set(element.id, element.parent);
    for (const child of element.children) {
      if (!byId.has(child)) continue;
      const claims = parentClaims.get(child) ?? new Set(); claims.add(element.id); parentClaims.set(child, claims);
    }
  }
  for (const [child, claims] of parentClaims) {
    if (!parent.has(child) && claims.size === 1) parent.set(child, [...claims][0]);
  }
  for (const [child, owner] of parent) {
    const set = children.get(owner) ?? new Set(); set.add(child); children.set(owner, set);
  }
  for (const edge of snapshot.relationships) {
    const out = outgoing.get(edge.source) ?? []; out.push(edge); outgoing.set(edge.source, out);
    const into = incoming.get(edge.target) ?? []; into.push(edge); incoming.set(edge.target, into);
  }
  return { byId, byAspect, children, parent, outgoing, incoming };
}

export type GraphIndex = ReturnType<typeof indexGraph>;

