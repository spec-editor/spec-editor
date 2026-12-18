/**
 * Pure model of the Trace report: methodology-ordered aspect / parent / element
 * hierarchy, per-element lifecycle and relation columns, group roll-ups, sort
 * and filters. The window parameter only marks changed elements, it never
 * filters. No React, no MCP calls.
 *
 * @implements CON-118, CON-162, CON-215, CON-216, REQ-192
 */
import type { ElementSummary } from "@/graph/types";
import { selectOpenDefects } from "@/graph/openDefects";

export interface TraceFacts {
  /** `[passed, total]` acceptance criteria per element id. */
  criteria: Record<string, [number, number]>;
  lastVerify: Record<string, string>;
  /** element id -> dead implementation paths. */
  deadPaths: Record<string, string[]>;
  implementedBy: Record<string, number>;
  /** element id -> ISO time of last change (for age sort and the window mark). */
  changedAt: Record<string, string>;
}

export interface TraceRow {
  kind: "element";
  id: string;
  status: string;
  delivery: string;
  openDefects: string[];
  implementedBy: number;
  criteriaPassed: number;
  criteriaTotal: number;
  lastVerify: string | null;
  suspectLinks: number;
  stalePaths: string[];
  changedAt: string | null;
  changed: boolean;
  relTypes: string[];
}
export interface TraceGroup {
  kind: "group";
  key: string;
  count: number;
  releasedPct: number;
  openDefects: number;
  children: Array<TraceGroup | TraceRow>;
}

export interface TraceFilters {
  status?: string;
  delivery?: string;
  relType?: string;
  onlyOpenDefects?: boolean;
  onlyUncovered?: boolean;
  onlyUnobservedTested?: boolean;
}

export const OBSERVED_SHARE_KIND = "delivery/observed-share-per-day";

export interface ObservedShareSummary {
  value: number;
  observed: number;
  observable?: number;
  tested: number;
  ts?: string;
}

const finiteNum = (v: unknown): number | undefined =>
  typeof v === "number" && Number.isFinite(v) ? v : undefined;

/** Parse the latest journaled `delivery/observed-share-per-day` payload. */
// @implements CON-162
export function parseObservedShare(
  events: ReadonlyArray<{ ts?: string; payload?: Record<string, unknown> }> | undefined,
): ObservedShareSummary | null {
  if (!Array.isArray(events) || events.length === 0) return null;
  const sorted = [...events].sort((a, b) => (b.ts ?? "").localeCompare(a.ts ?? ""));
  for (const ev of sorted) {
    const p = ev?.payload;
    if (!p || typeof p !== "object") continue;
    const observed = finiteNum(p.observed);
    const tested = finiteNum(p.tested);
    const observable = finiteNum(p.observable);
    if (observed === undefined || (tested === undefined && observable === undefined)) continue;
    const denom = observable ?? tested ?? 0;
    const value = finiteNum(p.value) ?? (denom > 0 ? observed / denom : 0);
    return {
      value,
      observed,
      ...(observable !== undefined ? { observable } : {}),
      tested: tested ?? denom,
      ...(typeof ev.ts === "string" ? { ts: ev.ts } : {}),
    };
  }
  return null;
}

/** Format the live-signal observed share together with the counts it is computed from. */
// @implements CON-162
export function formatObservedShare(share: ObservedShareSummary): string {
  const pct = Math.round(share.value * 100);
  if (share.observable !== undefined && share.observable !== share.tested) {
    return `${pct}% observed live (${share.observed}/${share.observable} observable, ${share.tested} tested)`;
  }
  const total = share.observable ?? share.tested;
  return `${pct}% observed live (${share.observed}/${total} tested)`;
}
export type SortKey = keyof Omit<TraceRow, "kind" | "relTypes" | "changed"> | "age";
export interface TraceOptions {
  methodologyOrder: string[];
  filters?: TraceFilters;
  sort?: { key: SortKey; dir: "asc" | "desc" };
  /** ISO time: elements changed at or after it are marked, none are hidden. */
  window?: string;
}

const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** Confirmed is the completed lifecycle state. */
export function isReleased(row: TraceRow): boolean {
  return row.delivery === "released" || row.status === "confirmed";
}

export function reportAge(timestamp: string, now = Date.now()): string {
  const at = Date.parse(timestamp);
  if (!Number.isFinite(at)) return "Invalid change timestamp";
  if (at > now) return "Change timestamp is in the future";
  const seconds = Math.floor((now - at) / 1000);
  if (seconds < 60) return "<1m";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  return `${Math.floor(seconds / 86400)}d`;
}

export type RequirementCheckState = "none" | "pending" | "passed";

export interface ImportedRequirementProof {
  implementedBy: number;
  hasCodeLink: boolean;
  criteriaPassed: number;
  criteriaTotal: number;
  checkState: RequirementCheckState;
}

// @implements CON-216, CON-216.render_imported_requirement_proof
export function countCodeLinks(attributes: Record<string, unknown> | undefined): number {
  const locs = attributes?.code_locations;
  if (!Array.isArray(locs)) return 0;
  return locs.filter((entry) => {
    if (typeof entry === "string") return entry.trim().length > 0;
    if (entry && typeof entry === "object") {
      const path = (entry as Record<string, unknown>).path;
      return typeof path === "string" && path.trim().length > 0;
    }
    return false;
  }).length;
}

// @implements CON-216, CON-216.render_imported_requirement_proof
export function requirementProofOf(row: TraceRow): ImportedRequirementProof {
  const checkState: RequirementCheckState =
    row.criteriaTotal === 0 ? "none" : row.criteriaPassed > 0 ? "passed" : "pending";
  return {
    implementedBy: row.implementedBy,
    hasCodeLink: row.implementedBy > 0,
    criteriaPassed: row.criteriaPassed,
    criteriaTotal: row.criteriaTotal,
    checkState,
  };
}

// @implements CON-216, CON-216.render_imported_requirement_proof
export function formatCriteriaCheckStatus(row: TraceRow): string {
  if (row.criteriaTotal === 0) return "No acceptance criteria";
  return row.criteriaPassed > 0
    ? `${row.criteriaPassed}/${row.criteriaTotal}`
    : `${row.criteriaTotal} criteria; confirmation pending`;
}

function rowOf(e: ElementSummary, f: TraceFacts, win?: string): TraceRow {
  const [passed, total] = f.criteria[e.id] ?? [0, 0];
  const rels = Object.values(e.relationships ?? {}).flat();
  const changedAt = f.changedAt[e.id] ?? null;
  return {
    kind: "element",
    id: e.id,
    status: e.status,
    delivery: String(e.attributes?.delivery_state ?? e.status),
    openDefects: [],
    // @implements CON-216 — count both incoming implements links and declared code_locations.
    implementedBy: (f.implementedBy[e.id] ?? 0) + countCodeLinks(e.attributes),
    criteriaPassed: passed,
    criteriaTotal: total,
    lastVerify: f.lastVerify[e.id] ?? null,
    suspectLinks: rels.filter((r) => (r as { suspected?: boolean }).suspected).length,
    stalePaths: f.deadPaths[e.id] ?? [],
    changedAt,
    changed: !!win && !!changedAt && changedAt >= win,
    relTypes: Object.keys(e.relationships ?? {}),
  };
}

export function buildTraceReport(elements: ElementSummary[], facts: TraceFacts, opts: TraceOptions): Array<TraceGroup> {
  const open = selectOpenDefects(
    elements,
    elements.flatMap((e) => (e.derived_from ?? []).map((s) => [e.id, s] as [string, string])),
  );
  // Open defects of an element: open bug sources that violate it.
  const defectsOf = new Map<string, string[]>();
  for (const e of elements) {
    if (!open.has(e.id)) continue;
    for (const r of e.relationships?.violates ?? []) {
      defectsOf.set(r.target, [...(defectsOf.get(r.target) ?? []), e.id]);
    }
  }
  const f = opts.filters ?? {};
  const rows = elements
    .map((e) => ({ e, r: { ...rowOf(e, facts, opts.window), openDefects: defectsOf.get(e.id) ?? [] } }))
    .filter(({ r }) => {
      if (f.status && r.status !== f.status) return false;
      if (f.delivery && r.delivery !== f.delivery) return false;
      if (f.relType && !r.relTypes.includes(f.relType)) return false;
      // @implements CON-121 -- only with open defects: exactly the in-delivery bugs.
      if (f.onlyOpenDefects && !open.has(r.id)) return false;
      if (f.onlyUncovered && r.criteriaTotal > 0) return false;
      // @implements CON-162 -- tested elements whose live signal has not been observed yet.
      if (f.onlyUnobservedTested && r.status !== "tested") return false;
      return true;
    });

  const sorter = (a: TraceRow, b: TraceRow): number => {
    if (!opts.sort) return cmp(a.id, b.id);
    const { key, dir } = opts.sort;
    const k = key === "age" ? "changedAt" : key;
    const av = a[k as keyof TraceRow];
    const bv = b[k as keyof TraceRow];
    const n = (v: unknown) => (Array.isArray(v) ? v.length : v ?? "");
    const x = n(av);
    const y = n(bv);
    const c = typeof x === "number" && typeof y === "number" ? x - y : cmp(String(x), String(y));
    return (dir === "desc" ? -c : c) || cmp(a.id, b.id);
  };

  const byId = new Map(rows.map(({ e, r }) => [e.id, { e, r }]));
  const children = new Map<string, string[]>();
  for (const { e } of rows) {
    if (e.parent && byId.get(e.parent)?.e.aspect === e.aspect) {
      children.set(e.parent, [...(children.get(e.parent) ?? []), e.id]);
    }
  }
  const seen = new Set<string>();
  const node = (id: string): TraceGroup | TraceRow => {
    seen.add(id);
    const { e, r } = byId.get(id)!;
    const kids = (children.get(e.id) ?? []).filter((c) => !seen.has(c));
    if (kids.length === 0) return r;
    return group(`${e.id}`, [r, ...orderKids(kids.map(node))]);
  };
  const leaves = (n: TraceGroup | TraceRow): TraceRow[] =>
    n.kind === "element" ? [n] : n.children.flatMap(leaves);
  function group(key: string, children: Array<TraceGroup | TraceRow>): TraceGroup {
    const all = children.flatMap(leaves);
    const released = all.filter(isReleased).length;
    return {
      kind: "group",
      key,
      count: all.length,
      releasedPct: all.length ? Math.round((released / all.length) * 100) : 0,
      openDefects: new Set(all.flatMap((r) => r.openDefects)).size,
      children,
    };
  }
  const roots = rows.filter(({ e }) => !e.parent || byId.get(e.parent)?.e.aspect !== e.aspect).map(({ e }) => e);
  const aspects = [...new Set(rows.map(({ e }) => e.aspect))].sort(
    (a, b) => {
      const ia = opts.methodologyOrder.indexOf(a);
      const ib = opts.methodologyOrder.indexOf(b);
      return (ia < 0 ? 1e9 : ia) - (ib < 0 ? 1e9 : ib) || cmp(a, b);
    },
  );
  const orderKids = (kids: Array<TraceGroup | TraceRow>) =>
    kids.sort((a, b) => sorter(a.kind === "element" ? a : (a.children[0] as TraceRow), b.kind === "element" ? b : (b.children[0] as TraceRow)));
  return aspects.map((a) => {
    const nodes = roots.filter((e) => e.aspect === a).map((e) => node(e.id));
    // Malformed cycles still contribute each row once to the aspect total.
    for (const { e } of rows) if (e.aspect === a && !seen.has(e.id)) nodes.push(node(e.id));
    return group(a, orderKids(nodes));
  });
}

export interface DuplicationPlaceSummary {
  path: string;
  start_line: number;
  end_line: number;
  symbol?: string;
  element_id?: string;
}

export interface DuplicationGroupSummary {
  id: string;
  kind: string;
  title: string;
  conflict: boolean;
  conflict_status: string;
  elements: string[];
  code_places: DuplicationPlaceSummary[];
}

export interface DuplicationMetricsNumbers {
  copy_share: number;
  copied_lines?: number;
  total_lines?: number;
  multi_place_rule_count: number;
  conflict_count: number;
}

export interface DuplicationModuleSummary extends DuplicationMetricsNumbers {
  module_id: string;
  title?: string;
}

export interface DuplicationReportData {
  project: DuplicationMetricsNumbers;
  modules: DuplicationModuleSummary[];
  groups: DuplicationGroupSummary[];
  text_report: string;
}

// @implements CON-215
export function formatCopyShare(share: number): string {
  const pct = Math.max(0, Number.isFinite(share) ? share : 0) * 100;
  return `${pct.toFixed(1).replace(/\.0$/, "")}%`;
}

// @implements CON-215
export function formatDuplicationTextReport(data: Omit<DuplicationReportData, "text_report">): string {
  const p = data.project;
  const linePart = p.copied_lines !== undefined && p.total_lines !== undefined ? ` (${p.copied_lines}/${p.total_lines} lines)` : "";
  const lines = [
    "Duplication Report",
    `Project: ${formatCopyShare(p.copy_share)} copy share${linePart} · ${p.multi_place_rule_count} multi-place rules · ${p.conflict_count} conflicts`,
    "",
    "Modules:",
  ];
  if (data.modules.length > 0) {
    for (const m of data.modules) {
      const label = m.title ? `${m.module_id} (${m.title})` : m.module_id;
      lines.push(`- ${label}: ${formatCopyShare(m.copy_share)} copy share · ${m.multi_place_rule_count} multi-place rules · ${m.conflict_count} conflicts`);
    }
  } else {
    lines.push("- none");
  }
  lines.push("", `Groups (${data.groups.length}):`);
  if (data.groups.length > 0) {
    for (const g of data.groups) {
      const els = g.elements.length ? g.elements.join(", ") : "none";
      const places = g.code_places.length
        ? g.code_places.map((c) => `${c.path}:${c.start_line}-${c.end_line}`).join(", ")
        : "none";
      lines.push(`- [${g.id}] ${g.title} | kind: ${g.kind} | status: ${g.conflict_status} | elements: ${els} | places: ${places}`);
    }
  } else {
    lines.push("- none");
  }
  return lines.join("\n");
}

// @implements CON-215
export function parseDuplicationReport(raw: unknown): DuplicationReportData | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (!("project" in r) && !("groups" in r) && !("findings" in r) && !("modules" in r)) return null;

  const projRaw = (r.project && typeof r.project === "object" ? r.project : {}) as Record<string, unknown>;
  const project: DuplicationMetricsNumbers = {
    copy_share: finiteNum(projRaw.copy_share) ?? 0,
    ...(finiteNum(projRaw.copied_lines) !== undefined ? { copied_lines: finiteNum(projRaw.copied_lines) } : {}),
    ...(finiteNum(projRaw.total_lines) !== undefined ? { total_lines: finiteNum(projRaw.total_lines) } : {}),
    multi_place_rule_count: finiteNum(projRaw.multi_place_rule_count) ?? 0,
    conflict_count: finiteNum(projRaw.conflict_count) ?? 0,
  };

  const modulesRaw = Array.isArray(r.modules) ? r.modules : [];
  const modules: DuplicationModuleSummary[] = modulesRaw
    .filter((m): m is Record<string, unknown> => !!m && typeof m === "object")
    .map((m) => ({
      module_id: String(m.module_id ?? m.id ?? ""),
      ...(typeof m.title === "string" && m.title ? { title: m.title } : {}),
      copy_share: finiteNum(m.copy_share) ?? 0,
      ...(finiteNum(m.copied_lines) !== undefined ? { copied_lines: finiteNum(m.copied_lines) } : {}),
      ...(finiteNum(m.total_lines) !== undefined ? { total_lines: finiteNum(m.total_lines) } : {}),
      multi_place_rule_count: finiteNum(m.multi_place_rule_count) ?? 0,
      conflict_count: finiteNum(m.conflict_count) ?? 0,
    }))
    .filter((m) => m.module_id.length > 0);

  const rawGroups = Array.isArray(r.groups) ? r.groups : Array.isArray(r.findings) ? r.findings : [];
  const groups: DuplicationGroupSummary[] = rawGroups
    .filter((g): g is Record<string, unknown> => !!g && typeof g === "object")
    .map((g, idx) => {
      const elsRaw = Array.isArray(g.elements) ? g.elements : Array.isArray(g.linked_elements) ? g.linked_elements : [];
      const elements = elsRaw.map((e) => String(e)).filter(Boolean);
      const placesRaw = Array.isArray(g.code_places) ? g.code_places : Array.isArray(g.places) ? g.places : [];
      const code_places: DuplicationPlaceSummary[] = placesRaw
        .filter((p): p is Record<string, unknown> => !!p && typeof p === "object" && typeof p.path === "string")
        .map((p) => {
          const start = finiteNum(p.start_line) ?? finiteNum(p.startLine) ?? 1;
          const end = finiteNum(p.end_line) ?? finiteNum(p.endLine) ?? start;
          return {
            path: String(p.path),
            start_line: start,
            end_line: Math.max(start, end),
            ...(typeof p.symbol === "string" && p.symbol ? { symbol: p.symbol } : {}),
            ...(typeof p.element_id === "string" && p.element_id ? { element_id: p.element_id } : {}),
          };
        });
      const conflict = Boolean(g.conflict || g.conflict_status === "conflict");
      const id = String(g.id ?? g.finding_id ?? `DUP-${idx + 1}`);
      return {
        id,
        kind: String(g.kind ?? "code_block"),
        title: String(g.title ?? g.rule ?? id),
        conflict,
        conflict_status: typeof g.conflict_status === "string" ? g.conflict_status : conflict ? "conflict" : "consistent",
        elements,
        code_places,
      };
    });

  const base = { project, modules, groups };
  const text_report = typeof r.text_report === "string" && r.text_report.trim().length > 0
    ? r.text_report
    : formatDuplicationTextReport(base);
  return { ...base, text_report };
}
