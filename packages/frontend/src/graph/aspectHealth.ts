/**
 * Pure per-aspect health summary behind the aspect overview: element count,
 * one count per health state, code/test coverage of the aspect's requirements,
 * and the exact element lists (id, title, reason) those numbers count.
 * Aspects are ordered by problem elements (violated, affected, hole), most first.
 *
 * @implements WID-128
 * @implements WID-129
 */
import { REQUIREMENT_ASPECTS } from "./health";
import type { AspectCoverage } from "@/mcp/useMetrics";
import type { ElementSummary, GraphModel, HealthStatus } from "./types";

/** Segment order of the bar; `bug` rolls into `violated` (an open bug is a violation). */
export const BAR_STATES = ["violated", "affected", "hole", "deprecated", "ok"] as const;
export type BarState = (typeof BAR_STATES)[number];
export const PROBLEM_STATES: BarState[] = ["violated", "affected", "hole"];

export interface CountedElement {
  id: string;
  title: string;
  reason: string;
}

export interface CoverageFigure {
  covered: number;
  total: number;
  /** Rounded percentage; null when the aspect has no requirements. */
  pct: number | null;
  /** The requirements that do not reach code / a test. */
  missing: CountedElement[];
}

export interface AspectHealthRow {
  aspect: string;
  count: number;
  segments: Record<BarState, CountedElement[]>;
  problems: number;
  code: CoverageFigure;
  tests: CoverageFigure;
}

const REASON: Record<BarState, string> = {
  violated: "Violated by an open bug",
  affected: "Implements a violated element",
  hole: "Requirement leaf with no implementation and no test",
  deprecated: "Status is deprecated",
  ok: "No open bug and no gap",
};

function barState(h: HealthStatus): BarState {
  return h === "bug" ? "violated" : h;
}

export type MissingPart = "code" | "test" | "both" | "none";

/**
 * Which coverage part each requirement lacks, including none when complete.
 * Code includes the `bound` @implements bindings.
 *
 * @implements WID-142
 */
export function missingParts(
  elements: ElementSummary[],
  model: GraphModel,
  bound: ReadonlySet<string> = new Set(),
): Map<string, MissingPart> {
  const code = new Set(bound);
  const tested = new Set<string>();
  for (const e of model.edges) {
    if (e.relType === "implements") { code.add(e.source); code.add(e.target); }
    else if (e.relType === "tested_by") { tested.add(e.source); tested.add(e.target); }
  }
  const out = new Map<string, MissingPart>();
  for (const el of elements) {
    if (!REQUIREMENT_ASPECTS.has(el.aspect)) continue;
    const noCode = !code.has(el.id);
    const noTest = !tested.has(el.id);
    out.set(el.id, noCode && noTest ? "both" : noCode ? "code" : noTest ? "test" : "none");
  }
  return out;
}

export function buildAspectHealth(
  elements: ElementSummary[],
  model: GraphModel,
  bound: ReadonlySet<string> = new Set(),
): AspectHealthRow[] {
  const health = new Map(model.nodes.map((n) => [n.id, n.health]));
  const violators = new Map<string, string[]>();
  const implemented = new Set<string>(bound);
  const tested = new Set<string>();
  for (const e of model.edges) {
    if (e.relType === "violates") violators.set(e.target, [...(violators.get(e.target) ?? []), e.source]);
    else if (e.relType === "implements") {
      implemented.add(e.source);
      implemented.add(e.target);
    } else if (e.relType === "tested_by") {
      tested.add(e.source);
      tested.add(e.target);
    }
  }
  const rows = new Map<string, AspectHealthRow>();
  const figure = (): CoverageFigure => ({ covered: 0, total: 0, pct: null, missing: [] });
  for (const el of elements) {
    let row = rows.get(el.aspect);
    if (!row) {
      row = {
        aspect: el.aspect, count: 0, problems: 0, code: figure(), tests: figure(),
        segments: { violated: [], affected: [], hole: [], deprecated: [], ok: [] },
      };
      rows.set(el.aspect, row);
    }
    const title = el.title || el.id;
    const raw = health.get(el.id) ?? "ok";
    const state = barState(raw);
    const by = violators.get(el.id);
    const reason = raw === "bug" ? "Open bug" : state === "violated" && by?.length ? `${REASON.violated}: ${by.join(", ")}` : REASON[state];
    row.count += 1;
    row.segments[state].push({ id: el.id, title, reason });
    if (PROBLEM_STATES.includes(state)) row.problems += 1;
    if (REQUIREMENT_ASPECTS.has(el.aspect)) {
      for (const [fig, set, what] of [[row.code, implemented, "code"], [row.tests, tested, "a test"]] as const) {
        fig.total += 1;
        if (set.has(el.id)) fig.covered += 1;
        else fig.missing.push({ id: el.id, title, reason: `No ${what} reaches this requirement` });
      }
    }
  }
  for (const row of rows.values()) {
    for (const fig of [row.code, row.tests]) fig.pct = fig.total ? Math.round((100 * fig.covered) / fig.total) : null;
  }
  return [...rows.values()].sort((a, b) => b.problems - a.problems || b.count - a.count || a.aspect.localeCompare(b.aspect));
}

/**
 * Aspects with no coverage data: no @implements marker and no verify record.
 * The overview and the trace map show these as "no data", never as hole.
 *
 * @implements WID-086
 */
export function noDataAspects(rows: AspectCoverage[] | undefined): Set<string> {
  return new Set(
    (rows ?? []).filter((r) => (r.code_ratio ?? null) === null && r.no_verify_records).map((r) => r.aspect_id),
  );
}

/** A coverage figure from the run_metrics row; null pct = "no data". */
export function metricFigure(row: AspectCoverage | undefined, k: "code" | "tests"): { pct: number | null; covered: number; total: number } {
  if (!row) return { pct: null, covered: 0, total: 0 };
  const ratio = k === "code" ? row.code_ratio ?? null : row.no_verify_records ? null : row.completeness_ratio ?? null;
  return {
    pct: ratio === null ? null : Math.round(ratio * 100),
    covered: (k === "code" ? row.code_elements : row.completeness_elements) ?? 0,
    total: row.total_elements,
  };
}
