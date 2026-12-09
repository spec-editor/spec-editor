/**
 * Pure data builder for the coverage matrix: no React, no MCP calls. Rows are
 * the top-level requirements of the selected aspect (or of the whole model).
 * Implemented and stale paths come from the traceability report data
 * (`coverage_divergence`), tested / acceptance passed from the criteria counts,
 * the rest from the element list. Each cell carries the counted element ids.
 *
 * @implements WID-088, CON-038, CON-119
 */
import type { ElementSummary } from "@/graph/types";
import { selectOpenDefects } from "@/graph/openDefects";
import { REQUIREMENT_ASPECTS } from "@/graph/health";

export const COLUMNS = [
  "implemented",
  "tested",
  "acceptance passed",
  "open defects",
  "stale paths",
  "sensors",
  "alerts",
] as const;
export type Column = (typeof COLUMNS)[number];

export interface Divergence {
  dead_paths: Record<string, string[]>;
  confirmed_without_implements: string[];
}

export type Remote<T> = { state: "loading" } | { state: "error"; message: string } | { state: "ok"; data: T };
export type Cell = { state: "loading" } | { state: "error"; message: string } | { state: "ok"; ids: string[] };

export interface MatrixRow {
  req: ElementSummary;
  cells: Record<Column, Cell>;
}


export function buildCoverageMatrix(
  elements: ElementSummary[],
  aspect: string | null,
  div: Remote<Divergence>,
  criteria: Remote<Record<string, number>>,
): MatrixRow[] {
  const byId = new Map(elements.map((e) => [e.id, e]));
  const subtree = (e: ElementSummary): ElementSummary[] => [
    e,
    ...e.children.flatMap((c) => (byId.has(c) ? subtree(byId.get(c)!) : [])),
  ];
  const violating = new Map<string, string[]>();
  // Counted like buildObservability: one entry per `measures` link to a leaf.
  const sensing = new Map<string, string[]>();
  const alerting = new Map<string, string[]>();
  const open = selectOpenDefects(
    elements,
    elements.flatMap((e) => (e.derived_from ?? []).map((s) => [e.id, s] as [string, string])),
  );
  for (const e of elements) {
    for (const r of e.relationships?.violates ?? []) {
      if (open.has(e.id)) violating.set(r.target, [...(violating.get(r.target) ?? []), e.id]);
    }
    const bucket = e.element_type === "gauge" ? sensing : e.element_type === "alert" ? alerting : null;
    if (!bucket) continue;
    for (const r of e.relationships?.measures ?? []) {
      bucket.set(r.target, [...(bucket.get(r.target) ?? []), e.id]);
    }
  }
  const from = <T,>(r: Remote<T>, f: (d: T) => string[]): Cell => (r.state === "ok" ? { state: "ok", ids: f(r.data) } : r);
  return elements
    .filter((e) => e.element_type === "requirement" && !e.parent && (!aspect || e.aspect === aspect))
    .map((req) => {
      const tree = subtree(req);
      const ids = tree.map((t) => t.id);
      // A requirement leaf as buildObservability defines it: a childless element of a requirement aspect.
      const leafIds = tree.filter((t) => REQUIREMENT_ASPECTS.has(t.aspect) && t.children.length === 0).map((t) => t.id);
      const tested = (c: Record<string, number>) => tree.filter((t) => (c[t.id] ?? 0) > 0);
      return {
        req,
        cells: {
          implemented: from(div, (d) => (d.confirmed_without_implements.includes(req.id) ? [] : [req.id])),
          tested: from(criteria, (c) => tested(c).map((t) => t.id)),
          "acceptance passed": from(criteria, (c) =>
            tested(c)
              .filter((t) => t.status === "confirmed" || t.status === "tested") // CON-119: tested counts as passed
              .map((t) => t.id),
          ),
          "open defects": { state: "ok", ids: ids.flatMap((id) => violating.get(id) ?? []) },
          "stale paths": from(div, (d) => ids.filter((id) => id in d.dead_paths)),
          sensors: { state: "ok", ids: leafIds.flatMap((id) => sensing.get(id) ?? []) },
          alerts: { state: "ok", ids: leafIds.flatMap((id) => alerting.get(id) ?? []) },
        },
      };
    });
}
