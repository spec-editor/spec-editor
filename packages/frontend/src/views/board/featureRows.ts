/**
 * views/board/featureRows.ts — the feature-level row model of the
 * Delivery «Features» tab, built from the same rows as the Board cards.
 *
 * @implements CON-170 — drop elements without a source, read source_kind, show approved feature sources only.
 * @implements CON-171 — stage of the least advanced element, progress N of M, where now, waits for.
 * @implements CON-173 — Show / Type / search filters, source-kind tabs, milestone alignment and the Done today fold.
 * @implements CON-173.filter_delivery_sources
 * @implements CON-174 — sources that are not approved sit in the Backlog.
 * @implements CON-222 — propagate stage durations and time_in_stage_s for segmented stage-time mini-bar.
 * @implements CON-222.render_stage_time_minibar
 * @implements CON-224 — shared freshness tiers, logarithmic lane-SLA fill and Recently changed spotlight helpers.
 * @implements CON-225 — per-feature freshness metadata, spotlight dimming/mover pill data and segmented stage-time durations.
 * @implements CON-225.render_features_freshness_and_minibar
 */
import { whereNowLabel } from "./DeliveryBoard";
import { orderByRank } from "./ownerRank";
import type { Usage } from "./usage";

export type FreshnessTier = "fresh" | "neutral" | "warm" | "stale";

export const FRESHNESS_THRESHOLDS_S = {
  fresh: 15 * 60,
  neutral: 2 * 3600,
  warm: 12 * 3600,
} as const;

export const LANE_SLA_SECONDS: Record<string, number> = {
  coding: 4 * 3600,
  testing: 1 * 3600,
  devops: 2 * 3600,
  analysis: 2 * 3600,
  manager: 2 * 3600,
  owner: 24 * 3600,
};

export const SPOTLIGHT_OPTIONS = [
  { value: "off", label: "Off", seconds: null },
  { value: "15m", label: "15m", seconds: 15 * 60 },
  { value: "1h", label: "1h", seconds: 3600 },
  { value: "24h", label: "24h", seconds: 24 * 3600 },
] as const;

export type SpotlightWindow = (typeof SPOTLIGHT_OPTIONS)[number]["value"];

export const MINI_BAR_STAGES = ["analysis", "coding", "testing", "devops"] as const;
export type MiniBarStage = (typeof MINI_BAR_STAGES)[number];

export interface StageDurations {
  analysis: number;
  coding: number;
  testing: number;
  devops: number;
}

export interface FeatureFlowBudget {
  stage: string;
  time_in_stage_s: number;
  budget_s?: number | null;
  overrun_s?: number;
  is_over_budget?: boolean;
  prev_stage?: string | null;
  previous_stage?: string | null;
  stage_durations_s?: Partial<Record<string, number>> | null;
  stage_durations?: Partial<Record<string, number>> | null;
  stage_times_s?: Partial<Record<string, number>> | null;
  time_by_stage_s?: Partial<Record<string, number>> | null;
}

// @implements CON-224
// @implements CON-225
export function classifyFreshnessTier(timeInStageS: number | null | undefined): FreshnessTier | null {
  if (timeInStageS == null || !Number.isFinite(timeInStageS) || timeInStageS < 0) return null;
  if (timeInStageS < FRESHNESS_THRESHOLDS_S.fresh) return "fresh";
  if (timeInStageS < FRESHNESS_THRESHOLDS_S.neutral) return "neutral";
  if (timeInStageS <= FRESHNESS_THRESHOLDS_S.warm) return "warm";
  return "stale";
}

// @implements CON-224
// @implements CON-225
export function formatCompactAge(seconds: number | null | undefined): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  if (total < 3600) return `${Math.floor(total / 60)}m`;
  if (total < 86400) return `${Math.floor(total / 3600)}h`;
  return `${Math.floor(total / 86400)}d`;
}

// @implements CON-224
// @implements CON-225
export function computeLogSlaFillPct(timeInStageS: number | null | undefined, laneOrStage: string): number {
  const key = laneOrStage.trim().toLowerCase();
  const sla = LANE_SLA_SECONDS[key] ?? 2 * 3600;
  if (timeInStageS == null || !Number.isFinite(timeInStageS) || timeInStageS <= 0 || sla <= 0) return 0;
  if (timeInStageS >= sla) return 100;
  return Math.min(100, Math.max(0, (Math.log1p(timeInStageS) / Math.log1p(sla)) * 100));
}

// @implements CON-224
// @implements CON-225
export function spotlightWindowSeconds(window: SpotlightWindow): number | null {
  return SPOTLIGHT_OPTIONS.find((o) => o.value === window)?.seconds ?? null;
}

// @implements CON-224
// @implements CON-225
export function isSpotlightDimmed(timeInStageS: number | null | undefined, window: SpotlightWindow): boolean {
  const limit = spotlightWindowSeconds(window);
  if (limit == null) return false;
  return timeInStageS == null || !Number.isFinite(timeInStageS) || timeInStageS > limit;
}

// @implements CON-225
export function normalizeMiniBarStage(raw: string | null | undefined): MiniBarStage | null {
  if (!raw || typeof raw !== "string") return null;
  const norm = raw.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if (
    norm === "analysis" ||
    norm === "incoming" ||
    norm === "waiting_for_analysis" ||
    norm === "analyzing" ||
    norm === "manager" ||
    norm === "planning" ||
    norm === "waiting_for_plan" ||
    norm === "waiting_for_dispatch" ||
    norm === "planned"
  ) {
    return "analysis";
  }
  if (norm === "coding" || norm === "waiting_for_coding" || norm === "in_progress" || norm === "implementing") {
    return "coding";
  }
  if (
    norm === "testing" ||
    norm === "tested" ||
    norm === "verification" ||
    norm === "waiting_for_verification" ||
    norm === "verifying"
  ) {
    return "testing";
  }
  if (
    norm === "devops" ||
    norm === "deploy" ||
    norm === "deploying" ||
    norm === "release" ||
    norm === "owner" ||
    norm === "closed_unconfirmed" ||
    norm === "waiting_for_promotion" ||
    norm === "promoted"
  ) {
    return "devops";
  }
  return null;
}

function stageToMiniBarStage(stage: Stage): MiniBarStage | null {
  switch (stage) {
    case "Analysis":
    case "Planned":
      return "analysis";
    case "Coding":
      return "coding";
    case "Testing":
    case "Tested":
      return "testing";
    case "Release":
      return "devops";
    case "Done":
      return null;
  }
}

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
  /** CON-225: flow stage, time in stage, optional previous stage and stage durations. */
  flow_budget?: FeatureFlowBudget | null;
  time_in_stage_s?: number | null;
  stage_time_s?: number | null;
  age?: string | null;
  prev_stage?: string | null;
  previous_stage?: string | null;
  stage_durations_s?: Partial<Record<string, number>> | null;
  stage_durations?: Partial<Record<string, number>> | null;
  stage_times_s?: Partial<Record<string, number>> | null;
  time_by_stage_s?: Partial<Record<string, number>> | null;
  stage_times_min?: Partial<Record<string, number>> | null;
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
  timeInStageS: number | null;
  freshnessTier: FreshnessTier | null;
  freshnessAge: string | null;
  previousStage: string | null;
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
  /** CON-225: seconds in current stage for the freshest active movement on this feature, or null when unknown. */
  timeInStageS: number | null;
  /** CON-225: freshness tier (<15m fresh, 15m–2h neutral, 2h–12h warm, >12h stale), or null when unknown. */
  freshnessTier: FreshnessTier | null;
  /** CON-225: compact relative age string (e.g. "45s", "5m", "3h") for the breathing dot and spotlight mover pill. */
  freshnessAge: string | null;
  /** CON-225: previous stage of the most recent mover when known (for "from <prev_stage> · <age>"). */
  previousStage: string | null;
  /** CON-225: segmented stage durations (seconds) across analysis | coding | testing | devops. */
  stageDurations: StageDurations;
  /** CON-225: true when explicit multi-stage durations were provided; false when falling back to time_in_stage_s. */
  hasStageDurations: boolean;
  /** CON-225: active mini-bar stage key (analysis | coding | testing | devops), or null when Done. */
  activeMiniBarStage: MiniBarStage | null;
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

function extractRowTimeInStageS(row: FeatureSourceRow, now: Date): number | null {
  const candidates = [row.flow_budget?.time_in_stage_s, row.time_in_stage_s, row.stage_time_s];
  for (const val of candidates) {
    if (typeof val === "number" && Number.isFinite(val) && val >= 0) return val;
  }
  if (
    row.where_now?.state === "between_steps" &&
    typeof row.where_now.minutes === "number" &&
    Number.isFinite(row.where_now.minutes)
  ) {
    return Math.max(0, row.where_now.minutes * 60);
  }
  const tsCandidates = [row.last_plan_event, row.age, row.confirmed_at];
  for (const rawTs of tsCandidates) {
    if (typeof rawTs === "string" && /^\d{4}-\d{2}-\d{2}T/.test(rawTs.trim())) {
      const parsed = Date.parse(rawTs.trim());
      if (!Number.isNaN(parsed)) {
        return Math.max(0, (now.getTime() - parsed) / 1000);
      }
    }
  }
  return null;
}

// @implements CON-224
// @implements CON-225
export function extractRowPreviousStage(
  row: Pick<FeatureSourceRow, "prev_stage" | "previous_stage" | "flow_budget" | "where_now">,
): string | null {
  const candidates = [
    row.prev_stage,
    row.previous_stage,
    row.flow_budget?.prev_stage,
    row.flow_budget?.previous_stage,
    typeof row.where_now?.prev_stage === "string" ? row.where_now.prev_stage : null,
    typeof row.where_now?.previous_stage === "string" ? row.where_now.previous_stage : null,
  ];
  for (const val of candidates) {
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return null;
}

function extractMemberStageDurations(row: FeatureSourceRow): { durations: StageDurations; found: boolean } {
  const durations: StageDurations = { analysis: 0, coding: 0, testing: 0, devops: 0 };
  let found = false;
  const secMaps = [
    row.stage_durations_s,
    row.stage_durations,
    row.stage_times_s,
    row.time_by_stage_s,
    row.flow_budget?.stage_durations_s,
    row.flow_budget?.stage_durations,
    row.flow_budget?.stage_times_s,
    row.flow_budget?.time_by_stage_s,
  ];
  for (const map of secMaps) {
    if (!map || typeof map !== "object") continue;
    let mapUsed = false;
    for (const [k, v] of Object.entries(map)) {
      const stage = normalizeMiniBarStage(k);
      if (stage && typeof v === "number" && Number.isFinite(v) && v >= 0) {
        durations[stage] += v;
        mapUsed = true;
      }
    }
    if (mapUsed) {
      found = true;
      break;
    }
  }
  if (!found && row.stage_times_min && typeof row.stage_times_min === "object") {
    for (const [k, v] of Object.entries(row.stage_times_min)) {
      const stage = normalizeMiniBarStage(k);
      if (stage && typeof v === "number" && Number.isFinite(v) && v >= 0) {
        durations[stage] += v * 60;
        found = true;
      }
    }
  }
  return { durations, found };
}

/**
 * One row per source: its elements grouped, stage and progress derived.
 * Elements without a source are dropped; source kind comes from delivery_board.
 */
// @implements CON-170
// @implements CON-171
// @implements CON-222
// @implements CON-222.render_stage_time_minibar
// @implements CON-225
// @implements CON-225.render_features_freshness_and_minibar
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
      const elTimeInStageS = extractRowTimeInStageS(row, now);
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
        timeInStageS: elTimeInStageS,
        freshnessTier: classifyFreshnessTier(elTimeInStageS),
        freshnessAge: formatCompactAge(elTimeInStageS),
        previousStage: extractRowPreviousStage(row),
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

    const activePool = elements.filter((e) => !e.confirmed && !e.tested && e.timeInStageS != null);
    const openPool = activePool.length > 0 ? activePool : elements.filter((e) => !e.confirmed && e.timeInStageS != null);
    const timedPool = openPool.length > 0 ? openPool : elements.filter((e) => e.timeInStageS != null);
    const freshest = timedPool.length > 0
      ? timedPool.reduce((a, b) => ((b.timeInStageS ?? Infinity) < (a.timeInStageS ?? Infinity) ? b : a))
      : null;
    const timeInStageS = freshest?.timeInStageS ?? null;
    const freshnessTier = done ? null : classifyFreshnessTier(timeInStageS);
    const freshnessAge = formatCompactAge(timeInStageS);
    const previousStage =
      freshest?.previousStage ??
      elements.find((e) => e.previousStage)?.previousStage ??
      null;

    const leastMember = members.find((m) => m.row.element === least.id);
    const activeMiniBarStage: MiniBarStage | null = done
      ? null
      : (normalizeMiniBarStage(leastMember?.row.flow_budget?.stage) ?? stageToMiniBarStage(least.stage));

    const stageDurations: StageDurations = { analysis: 0, coding: 0, testing: 0, devops: 0 };
    let explicitDurationFound = false;
    const seenMaps = new Set<object>();
    for (const { row } of members) {
      const candidateMaps = [
        row.stage_durations_s,
        row.stage_durations,
        row.stage_times_s,
        row.time_by_stage_s,
        row.flow_budget?.stage_durations_s,
        row.flow_budget?.stage_durations,
        row.flow_budget?.stage_times_s,
        row.flow_budget?.time_by_stage_s,
        row.stage_times_min,
      ].filter((m): m is Record<string, number> => Boolean(m && typeof m === "object"));
      if (candidateMaps.length > 0 && candidateMaps.every((m) => seenMaps.has(m))) continue;
      for (const m of candidateMaps) seenMaps.add(m);
      const { durations, found } = extractMemberStageDurations(row);
      if (found) {
        explicitDurationFound = true;
        for (const s of MINI_BAR_STAGES) {
          stageDurations[s] += durations[s];
        }
      }
    }
    const totalExplicitS = MINI_BAR_STAGES.reduce((acc, s) => acc + stageDurations[s], 0);
    const hasStageDurations = explicitDurationFound && totalExplicitS > 0;
    if (!hasStageDurations && activeMiniBarStage && timeInStageS != null) {
      stageDurations[activeMiniBarStage] = timeInStageS;
    }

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
      timeInStageS,
      freshnessTier,
      freshnessAge,
      previousStage,
      stageDurations,
      hasStageDurations,
      activeMiniBarStage,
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
