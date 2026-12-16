/**
 * views/board/featureRows.ts — the feature-level row model of the
 * Delivery «Features» tab, built from the same rows as the Board cards.
 *
 * @implements CON-170 — drop elements without a source, read source_kind, show approved feature sources only.
 * @implements CON-171 — stage of the least advanced element, progress N of M, where now, waits for.
 * @implements CON-173 — Show / Type / search filters, source-kind tabs, milestone alignment and the Done today fold.
 * @implements CON-173.filter_delivery_sources
 * @implements CON-174 — sources that are not approved sit in the Backlog.
 */
import { whereNowLabel } from "./DeliveryBoard";
import { orderByRank } from "./ownerRank";
import type { Usage } from "./usage";

export interface FeatureSourceRow {
  element: string;
  source: string | null;
  plan: string | null;
  where_now: { state: string; [k: string]: unknown };
  last_plan_event: string | null;
  title?: string | null;
  /** Source text; its first line stands in for a missing title. */
  text?: string | null;
  next_step: string | null;
  question_id: string | null;
  status?: string;
  archived?: boolean;
  /** False for a backlog source. */
  owner_approved?: boolean | null;
  /** False for helper elements that are not acceptance targets. */
  acceptance_target?: boolean;
  confirmed_at?: string | null;
  /** COM-2331: owner rank (higher served first), pause flag, queue position and attempt. */
  owner_rank?: number | null;
  owner_paused?: boolean;
  queue_position?: number | null;
  attempt?: number | null;
  /** CON-206: pipeline order of an unranked source — wave, then severity, then age. */
  wave?: number | null;
  severity?: string | null;
  created_at?: string | null;
  /** COM-2340: tokens, equivalent cost and time of the element, from the server. */
  usage?: Usage;
  /** Optional source tags and explicit release/milestone label for screen grouping. */
  tags?: string[] | null;
  release?: string | null;
  /** Optional element type and milestone membership (SRC-1257 / COM-3041). */
  element_type?: string | null;
  milestone?: string | null;
  milestones?: string[] | null;
  /** CON-170: source kind supplied by delivery_board (feature, bug, technical, check). */
  source_kind?: string | null;
}

export const SOURCE_KINDS = ["feature", "bug", "technical", "check"] as const;
export type SourceKind = (typeof SOURCE_KINDS)[number];

export const STAGES = ["Analysis", "Planned", "Coding", "Testing", "Tested", "Release", "Done"] as const;
export type Stage = (typeof STAGES)[number];

const LANE_STAGE: Record<string, Stage> = {
  analysis: "Analysis",
  manager: "Planned",
  coding: "Coding",
  testing: "Testing",
  devops: "Release",
  owner: "Release",
  closed_unconfirmed: "Release",
};

export interface FeatureElement {
  id: string;
  lane: string;
  stage: Stage;
  plan: string | null;
  nextStep: string | null;
  confirmed: boolean;
  /** Status tested: criteria passed, awaiting the live signal. */
  tested: boolean;
  target: boolean;
  whereNow: string;
  blockedBy: string[];
  /** Raw where-now state and reason; last plan event time. */
  whereState: string;
  whereReason: string | null;
  lastEvent: string | null;
  usage: Usage | null;
}

export interface FeatureRow {
  id: string;
  title: string;
  type: SourceKind;
  sourceKind: SourceKind;
  stage: Stage;
  confirmed: number;
  /** Tested target elements, counted apart from confirmed. */
  tested: number;
  total: number;
  whereNow: string;
  waitsFor: number;
  elements: FeatureElement[];
  approved: boolean;
  done: boolean;
  doneToday: boolean;
  ownerRank: number | null;
  paused: boolean;
  queuePosition: number | null;
  attempt: number | null;
  wave: number | null;
  severity: string | null;
  createdAt: string | null;
  /** COM-2340: the feature's equivalent cost and time, as the server summed them. */
  usage: Usage | null;
  /** Derived release group label (e.g. "Release 2.0", "Release 2.0.1", "Next version"), or null. */
  release: string | null;
  /** Optional milestone ids including this source (SRC-1257 / COM-3041). */
  milestones: string[];
}

export interface ReleaseGroup {
  label: string;
  rows: FeatureRow[];
  confirmed: number;
  tested: number;
  total: number;
}

export const UNASSIGNED_RELEASE = "Unassigned";

const VERSION_TAG_RE = /^(?:release[-_\s]?|v)?(\d+\.\d+(?:\.\d+)*)$/i;
const RELEASE_TITLE_RE = /^(?:RELEASE\s+|Next version\s*\(\s*)?(\d+\.\d+(?:\.\d+)*)\b/i;
const NEXT_VERSION_TITLE_RE = /^(?:AFTER RELEASE|BACKLOG|Next version)\b/i;

function normalizeReleaseLabel(raw: string): string {
  const trimmed = raw.trim();
  const ver = trimmed.match(VERSION_TAG_RE);
  if (ver) return `Release ${ver[1]}`;
  if (/^release\s+(\d+(?:\.\d+)*)$/i.test(trimmed)) {
    return `Release ${trimmed.replace(/^release\s+/i, "")}`;
  }
  return trimmed;
}

/**
 * Derive a display release group from explicit release/milestone metadata,
 * source tags (`release-2.0`, `release-2.0.1`, `2.0.1`, `next-version`,
 * `backlog`), or conventional title prefixes (`RELEASE 2.0:`, `2.0.1:`,
 * `Next version (2.0.1):`, `AFTER RELEASE:`).
 */
export function deriveReleaseGroup(
  explicitRelease: string | null | undefined,
  tags: readonly string[] | null | undefined,
  title: string | null | undefined,
): string | null {
  if (explicitRelease && explicitRelease.trim()) {
    return normalizeReleaseLabel(explicitRelease);
  }
  const cleanTags = (tags ?? []).map((t) => String(t).trim()).filter(Boolean);
  for (const tag of cleanTags) {
    const m = tag.match(VERSION_TAG_RE);
    if (m) return `Release ${m[1]}`;
  }
  const trimmedTitle = (title ?? "").trim();
  const titleVer = trimmedTitle.match(RELEASE_TITLE_RE);
  if (titleVer) return `Release ${titleVer[1]}`;
  const lowerTags = new Set(cleanTags.map((t) => t.toLowerCase()));
  if (lowerTags.has("next-version") || lowerTags.has("after-release")) {
    return "Next version";
  }
  if (NEXT_VERSION_TITLE_RE.test(trimmedTitle)) {
    return /^BACKLOG\b/i.test(trimmedTitle) ? "Backlog" : "Next version";
  }
  if (lowerTags.has("backlog")) {
    return "Backlog";
  }
  return null;
}

function compareReleaseLabels(a: string, b: string): number {
  if (a === b) return 0;
  if (a === UNASSIGNED_RELEASE) return 1;
  if (b === UNASSIGNED_RELEASE) return -1;
  const va = a.match(/^Release\s+(\d+(?:\.\d+)*)$/i);
  const vb = b.match(/^Release\s+(\d+(?:\.\d+)*)$/i);
  if (va && vb) {
    const pa = va[1].split(".").map(Number);
    const pb = vb[1].split(".").map(Number);
    const len = Math.max(pa.length, pb.length);
    for (let i = 0; i < len; i++) {
      const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
      if (diff !== 0) return diff;
    }
    return 0;
  }
  if (va) return -1;
  if (vb) return 1;
  const special = ["Next version", "Backlog"];
  const sa = special.indexOf(a);
  const sb = special.indexOf(b);
  if (sa >= 0 && sb >= 0) return sa - sb;
  if (sa >= 0) return -1;
  if (sb >= 0) return 1;
  return a.localeCompare(b);
}

/** Group already-ordered feature rows by release label with rolled-up progress. */
export function groupFeaturesByRelease(rows: FeatureRow[]): ReleaseGroup[] {
  const byLabel = new Map<string, FeatureRow[]>();
  for (const row of rows) {
    const label = row.release ?? UNASSIGNED_RELEASE;
    const bucket = byLabel.get(label);
    if (bucket) bucket.push(row);
    else byLabel.set(label, [row]);
  }
  return Array.from(byLabel.entries())
    .sort(([a], [b]) => compareReleaseLabels(a, b))
    .map(([label, groupRows]) => ({
      label,
      rows: groupRows,
      confirmed: groupRows.reduce((s, r) => s + r.confirmed, 0),
      tested: groupRows.reduce((s, r) => s + r.tested, 0),
      total: groupRows.reduce((s, r) => s + r.total, 0),
    }));
}

export interface FeatureFilters {
  show: "open" | "done" | "all";
  type: "all" | SourceKind;
  search: string;
  stage: "all" | Stage;
  milestone?: string;
}

export const DELIVERY_SOURCE_KIND_TABS = [
  { id: "features", kind: "feature" as const, label: "Features", tip: "One row per open feature source." },
  { id: "bugs", kind: "bug" as const, label: "Bugs", tip: "One row per open bug source." },
  { id: "technical", kind: "technical" as const, label: "Technical", tip: "One row per open technical source." },
  { id: "checks", kind: "check" as const, label: "Checks", tip: "One row per open consistency check source." },
] as const;

export type DeliverySourceTabId = (typeof DELIVERY_SOURCE_KIND_TABS)[number]["id"];

export const DEFAULT_FILTERS: FeatureFilters = { show: "open", type: "feature", search: "", stage: "all" };

const CONFIRMED_OPEN_RE = /^Confirmed source .+ has open elements\b/i;

function resolveSourceKind(
  id: string,
  members: Array<{ lane: string; row: FeatureSourceRow }>,
  own: FeatureSourceRow,
  title: string,
): SourceKind {
  const raw =
    own.source_kind ??
    members.find((m) => typeof m.row.source_kind === "string" && m.row.source_kind.trim())?.row.source_kind;
  if (typeof raw === "string" && raw.trim()) {
    const norm = raw.trim().toLowerCase();
    if ((SOURCE_KINDS as readonly string[]).includes(norm)) return norm as SourceKind;
    return norm === "breakpoint" ? "bug" : "technical";
  }
  if (/BUG/i.test(id)) return "bug";
  if (CONFIRMED_OPEN_RE.test(title)) return "check";
  return "feature";
}

const firstLine = (t: string | null | undefined): string => (t ?? "").split("\n").map((l) => l.trim()).find(Boolean) ?? "";

const sameDay = (iso: string | null | undefined, now: Date): boolean => {
  const t = iso ? new Date(iso) : null;
  return !!t && !Number.isNaN(t.getTime()) && t.toDateString() === now.toDateString();
};

/**
 * One row per source: its elements grouped, stage and progress derived.
 * Elements without a source are dropped; source kind comes from delivery_board.
 */
// @implements CON-170
// @implements CON-171
export function buildFeatureRows(lanes: Array<{ lane: string; rows: FeatureSourceRow[] }>, now: Date = new Date(), featureUsage: Record<string, Usage> = {}): FeatureRow[] {
  const groups = new Map<string, Array<{ lane: string; row: FeatureSourceRow }>>();
  for (const l of lanes) {
    for (const row of l.rows) {
      const el = typeof row.element === "string" ? row.element.trim() : "";
      if (row.archived || !el || el.startsWith("HOST-") || el.startsWith("M-") || row.element_type === "milestone") continue;
      const key = typeof row.source === "string" ? row.source.trim() : "";
      if (!key || key.startsWith("M-")) continue;
      groups.set(key, [...(groups.get(key) ?? []), { lane: l.lane, row }]);
    }
  }
  const out: FeatureRow[] = [];
  for (const [id, members] of groups) {
    const elements: FeatureElement[] = members.map(({ lane, row }) => {
      const confirmed = row.status === "confirmed";
      const tested = row.status === "tested";
      return {
        id: row.element,
        lane,
        stage: confirmed ? "Done" : tested ? "Tested" : (LANE_STAGE[lane] ?? "Analysis"),
        plan: row.plan && row.plan !== row.element ? row.plan : null,
        nextStep: row.next_step,
        confirmed,
        tested,
        target: row.acceptance_target !== false,
        whereNow: whereNowLabel(row.where_now, [row.element, row.source, row.plan]),
        whereState: row.where_now.state,
        whereReason: typeof row.where_now.reason === "string" ? row.where_now.reason : null,
        lastEvent: row.last_plan_event,
        usage: row.usage ?? null,
        blockedBy: ([] as unknown[]).concat(row.where_now.blocked_by ?? []).filter((b): b is string => typeof b === "string"),
      };
    });
    const least = elements.reduce((a, b) => (STAGES.indexOf(b.stage) < STAGES.indexOf(a.stage) ? b : a));
    const targets = elements.filter((e) => e.target);
    const own = members.find((m) => m.row.element === id)?.row ?? members[0].row;
    const done = elements.every((e) => e.confirmed);
    const confirmedAt = members.map((m) => m.row.confirmed_at).filter(Boolean).sort().pop();
    const title = own.title?.trim() || firstLine(own.text) || id;
    const allTags = Array.from(new Set(members.flatMap((m) => m.row.tags ?? [])));
    const explicitRelease = members.map((m) => m.row.release).find((v) => typeof v === "string" && v.trim()) ?? null;
    const rowMilestones = Array.from(
      new Set(
        members
          .flatMap((m) => [...(m.row.milestones ?? []), ...(m.row.milestone ? [m.row.milestone] : [])])
          .map((v) => String(v).trim())
          .filter(Boolean),
      ),
    );
    const sourceKind = resolveSourceKind(id, members, own, title);
    out.push({
      id,
      title,
      type: sourceKind,
      sourceKind,
      stage: least.stage,
      confirmed: targets.filter((e) => e.confirmed).length,
      tested: targets.filter((e) => e.tested).length,
      total: targets.length,
      whereNow: least.whereNow,
      waitsFor: new Set(elements.filter((e) => !e.confirmed && !e.tested).flatMap((e) => e.blockedBy)).size,
      elements,
      approved: members.every((m) => m.row.owner_approved !== false),
      done,
      doneToday: done && sameDay(confirmedAt, now),
      ownerRank: typeof own.owner_rank === "number" ? own.owner_rank : null,
      paused: own.owner_paused === true,
      queuePosition: own.queue_position ?? null,
      attempt: own.attempt ?? null,
      wave: typeof own.wave === "number" ? own.wave : null,
      severity: own.severity ?? null,
      createdAt: own.created_at ?? null,
      usage: featureUsage[id] ?? null,
      release: deriveReleaseGroup(explicitRelease, allTags, title),
      milestones: rowMilestones,
    });
  }
  return out;
}

const SEVERITY = ["critical", "high", "medium", "low"];

/**
 * Pipeline order: wave, then severity, then age (older first); the id never decides.
 */
// @implements CON-206
export function pipelineOrder(rows: FeatureRow[]): FeatureRow[] {
  const sev = (s: string | null) => { const i = SEVERITY.indexOf((s ?? "").toLowerCase()); return i < 0 ? SEVERITY.length : i; };
  const age = (t: string | null) => { const v = t ? Date.parse(t) : NaN; return Number.isNaN(v) ? Number.POSITIVE_INFINITY : v; };
  return rows.map((r, i) => ({ r, i })).sort((a, b) =>
    (a.r.wave ?? Number.POSITIVE_INFINITY) - (b.r.wave ?? Number.POSITIVE_INFINITY)
    || sev(a.r.severity) - sev(b.r.severity)
    || (age(a.r.createdAt) - age(b.r.createdAt) || 0)
    || a.i - b.i,
  ).map((x) => x.r);
}

/** Table rows (approved, after filters) and the Done today fold, plus the Backlog. */
// @implements CON-170
// @implements CON-173
// @implements CON-173.filter_delivery_sources
// @implements CON-174
export function splitFeatures(rows: FeatureRow[], f: FeatureFilters = DEFAULT_FILTERS) {
  const q = f.search.trim().toLowerCase();
  const milestoneFilter = (f.milestone ?? "").trim();
  const hasRowMilestones = Boolean(milestoneFilter) && rows.some((r) => r.milestones.length > 0);
  const match = (r: FeatureRow) =>
    (f.type === "all" || r.type === f.type)
    && (f.stage === "all" || r.stage === f.stage)
    && (!hasRowMilestones || r.milestones.includes(milestoneFilter))
    && (!q || r.id.toLowerCase().includes(q) || r.title.toLowerCase().includes(q));
  const backlog = rows.filter((r) => !r.approved && !r.done && match(r));
  const shown = rows.filter((r) => r.approved && match(r) && (f.show === "all" || (f.show === "done") === r.done));
  // CON-173: the Done today fold stays under the default Show = Open as well.
  const doneToday = rows.filter((r) => r.approved && r.doneToday && match(r));
  return { table: orderByRank(pipelineOrder(shown.filter((r) => !r.doneToday))), doneToday, backlog };
}

/**
 * Filter grouped Delivery source rows for a given source-kind tab or filter
 * (`feature` by default for the Features tab; `bug`, `technical` or `check`
 * for their respective tabs/filters), aligned with milestone filtering.
 */
// @implements CON-173
// @implements CON-173.filter_delivery_sources
export function filterDeliverySources(rows: FeatureRow[], overrides: Partial<FeatureFilters> = {}) {
  const merged: FeatureFilters = { ...DEFAULT_FILTERS, ...overrides };
  const milestoneFilter = (merged.milestone ?? "").trim();
  const scoped = milestoneFilter ? rows.filter((r) => r.milestones.includes(milestoneFilter)) : rows;
  return splitFeatures(scoped, { ...merged, milestone: undefined });
}
