/**
 * Pure health computation for the Trace Map. No React, no DOM.
 *
 * Precedence (highest wins): bug > violated > affected > hole > deprecated > ok.
 */
import type { GraphEdge, GraphModel, HealthStatus } from "./types";

import { selectOpenDefects } from "./openDefects";

const DEPRECATED_STATUS = "deprecated";

/** Aspects whose leaf elements are "requirements" for the purposes of holes. */
export const REQUIREMENT_ASPECTS = new Set([
  "modules",
  "user_scenarios",
  "user_interface",
  "data_entities",
  "non_functional",
]);

function groupByRelType(edges: GraphEdge[]): Map<string, GraphEdge[]> {
  const map = new Map<string, GraphEdge[]>();
  for (const edge of edges) {
    const bucket = map.get(edge.relType);
    if (bucket) bucket.push(edge);
    else map.set(edge.relType, [edge]);
  }
  return map;
}

/**
 * Compute health for every node in the model.
 *
 * - `bug`: open (non-deprecated) `SRC-BUG-*` nodes.
 * - `violated`: targets of `violates` edges sourced from an open bug;
 *   falling back to elements `derived_from` an open bug when that bug has
 *   no `violates` edge of its own.
 * - `affected`: implementation-aspect nodes that `implements` a violated node.
 * - `hole`: requirement-leaf nodes (aspects in `REQUIREMENT_ASPECTS`, no
 *   children) with no code and no test. Code is an incoming `implements`
 *   edge or an `@implements` binding of the code index (`bound`, the ids the
 *   `code_bindings` tool returns bindings for); a test is a `tested_by` edge.
 * - `deprecated`: status === "deprecated".
 * - else `ok`.
 */
export function computeHealth(
  model: GraphModel,
  bound: ReadonlySet<string> = new Set(),
): Map<string, HealthStatus> {
  const byRelType = groupByRelType(model.edges);
  const violatesEdges = byRelType.get("violates") ?? [];
  const derivedFromEdges = byRelType.get("derived_from") ?? [];
  const implementsEdges = byRelType.get("implements") ?? [];
  const testedByEdges = byRelType.get("tested_by") ?? [];
  const parentEdges = byRelType.get("parent") ?? [];

  const openDefects = selectOpenDefects(
    model.nodes,
    derivedFromEdges.map((e) => [e.source, e.target] as [string, string]),
  );
  const isOpenBug = (id: string): boolean => openDefects.has(id);

  const bugIds = new Set(openDefects.keys());

  // violated: targets of `violates` edges from open bugs.
  const violatedIds = new Set<string>();
  const bugsWithViolates = new Set<string>();
  for (const edge of violatesEdges) {
    if (isOpenBug(edge.source)) {
      violatedIds.add(edge.target);
      bugsWithViolates.add(edge.source);
    }
  }
  // Fallback: for open bugs with no `violates` edge, treat elements that are
  // `derived_from` that bug as violated instead.
  for (const bugId of bugIds) {
    if (bugsWithViolates.has(bugId)) continue;
    for (const edge of derivedFromEdges) {
      if (edge.target === bugId) violatedIds.add(edge.source);
    }
  }

  // affected: implementation nodes that `implements` a violated node.
  const affectedIds = new Set<string>();
  for (const edge of implementsEdges) {
    if (violatedIds.has(edge.target)) affectedIds.add(edge.source);
  }

  // hole: requirement leaves with no incoming `implements` and no `tested_by`.
  const hasChildren = new Set(parentEdges.map((e) => e.source));
  const hasIncomingImplements = new Set(implementsEdges.map((e) => e.target));
  const hasTestedBy = new Set<string>();
  for (const edge of testedByEdges) {
    hasTestedBy.add(edge.source);
    hasTestedBy.add(edge.target);
  }
  const holeIds = new Set<string>();
  for (const node of model.nodes) {
    if (!REQUIREMENT_ASPECTS.has(node.aspect)) continue;
    if (hasChildren.has(node.id)) continue; // not a leaf
    if (hasIncomingImplements.has(node.id) || bound.has(node.id)) continue;
    if (hasTestedBy.has(node.id)) continue;
    holeIds.add(node.id);
  }

  const health = new Map<string, HealthStatus>();
  for (const node of model.nodes) {
    let status: HealthStatus;
    if (bugIds.has(node.id)) status = "bug";
    else if (violatedIds.has(node.id)) status = "violated";
    else if (affectedIds.has(node.id)) status = "affected";
    else if (holeIds.has(node.id)) status = "hole";
    else if (node.status === DEPRECATED_STATUS) status = "deprecated";
    else status = "ok";
    health.set(node.id, status);
  }
  return health;
}

/** Return a new model with each node's `health` field set from `health`. */
export function applyHealth(
  model: GraphModel,
  health: Map<string, HealthStatus>,
): GraphModel {
  return {
    ...model,
    nodes: model.nodes.map((n) => ({
      ...n,
      health: health.get(n.id) ?? n.health,
    })),
  };
}
