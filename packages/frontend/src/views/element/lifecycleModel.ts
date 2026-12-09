/**
 * @implements WID-089
 *
 * Pure model of an element's five-stage lifecycle (analysis, plan, code,
 * verify, release), built only from that element's journal events: per stage
 * its state, start and end, attempts and stacked repeats (newest first), and
 * the gate decisions sitting between two stages. No events: every stage is
 * `not-reached`, no gates, no error.
 */

export const LIFECYCLE_STAGES = ["analysis", "plan", "code", "verify", "release"] as const;
export type LifecycleStage = (typeof LIFECYCLE_STAGES)[number];
export type StageState = "not-reached" | "in-progress" | "done" | "failed";

export interface LifecycleEvent {
  seq?: number;
  ts: string;
  kind: string;
  payload?: Record<string, unknown>;
  /** Delivery role the backend classified (COM-1462), null for non-delivery work. */
  role?: string | null;
  /** Lifecycle stage the backend classified (COM-1462), null when the event is no stage evidence. */
  stage?: LifecycleStage | null;
}

export interface StageRepeat {
  attempt: number;
  state: StageState;
  startedAt: string;
  endedAt: string | null;
}

export interface StageModel {
  stage: LifecycleStage;
  state: StageState;
  startedAt: string | null;
  endedAt: string | null;
  attempts: number;
  /** One segment per attempt, newest first; empty unless the stage failed and was repeated. */
  repeats: StageRepeat[];
  events: LifecycleEvent[];
}

export interface GateMarker {
  /** The marker sits between `after` and the next stage. */
  after: LifecycleStage;
  verdict: string;
  by: string;
  at: string;
}

export interface LifecycleModel {
  stages: StageModel[];
  gates: GateMarker[];
}

/** `gate/decision` payload `gate` name -> the stage the marker follows. */
const GATE_AFTER: Record<string, LifecycleStage> = {
  formulate: "analysis",
  review: "analysis",
  plan: "plan",
  release: "verify",
};

function outcomeOf(e: LifecycleEvent): "failed" | "done" | "progress" {
  const p = e.payload ?? {};
  const verdict = String(p.verdict ?? p.result ?? p.status ?? "").toLowerCase();
  // A task event reaches here only with the stage the backend gave it; other
  // events retain their explicit terminal-kind/verdict semantics.
  if (e.kind.startsWith("task/") && e.kind !== "task/verify") {
    if (e.kind === "task/failed") return "failed";
    if (e.kind === "task/done" || e.kind === "task/merge") return "done";
  }
  if (/fail|exhaust|reject|error/.test(e.kind) || /^(fail|failed|rejected|error)$/.test(verdict)) return "failed";
  if (/applied|merge|closed|done/.test(e.kind) || /^(pass|passed|ok|done|applied|merged|approved|success|succeeded)$/.test(verdict)) {
    return "done";
  }
  return "progress";
}

function buildStage(stage: LifecycleStage, events: LifecycleEvent[]): StageModel {
  if (events.length === 0) {
    return { stage, state: "not-reached", startedAt: null, endedAt: null, attempts: 0, repeats: [], events: [] };
  }
  const repeats: StageRepeat[] = [];
  let attempt = 1;
  let segmentStart = events[0].ts;
  let last: StageState = "in-progress";
  let lastEnd: string | null = null;
  for (const e of events) {
    const o = outcomeOf(e);
    if (o === "failed") {
      repeats.push({ attempt, state: "failed", startedAt: segmentStart, endedAt: e.ts });
      attempt += 1;
      segmentStart = e.ts;
      last = "failed";
      lastEnd = e.ts;
    } else if (o === "done") {
      last = "done";
      lastEnd = e.ts;
    } else if (last === "failed") {
      last = "in-progress";
      lastEnd = null;
    }
  }
  const failedOnly = last === "failed";
  const attempts = failedOnly ? repeats.length : repeats.length + 1;
  if (!failedOnly && repeats.length > 0) {
    repeats.push({ attempt, state: last, startedAt: segmentStart, endedAt: lastEnd });
  }
  return {
    stage,
    state: last,
    startedAt: events[0].ts,
    endedAt: last === "in-progress" ? null : lastEnd,
    attempts,
    repeats: repeats.length > 1 || (repeats.length === 1 && !failedOnly) ? repeats.slice().reverse() : [],
    events,
  };
}

/**
 * @implements WID-089
 *
 * @implements COM-1462
 *
 * One gate marker per stage boundary: a later decision at the same boundary
 * (e.g. a re-requested `plan` gate) supersedes the earlier one. An event
 * counts toward the stage the backend put on it (`stage`); the model keeps
 * no role->stage rule of its own.
 */
export function buildLifecycleModel(events: LifecycleEvent[]): LifecycleModel {
  const sorted = [...events].sort((a, b) => (a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : (a.seq ?? 0) - (b.seq ?? 0)));
  const byStage = new Map<LifecycleStage, LifecycleEvent[]>();
  const gateByAfter = new Map<LifecycleStage, GateMarker>();
  for (const e of sorted) {
    if (e.kind === "gate/decision") {
      const p = e.payload ?? {};
      const after = GATE_AFTER[String(p.gate ?? "")];
      if (after) {
        gateByAfter.set(after, { after, verdict: String(p.decision ?? ""), by: String(p.by ?? ""), at: String(p.created_at ?? e.ts) });
      }
      continue;
    }
    const stage = e.stage;
    if (!stage || !LIFECYCLE_STAGES.includes(stage)) continue;
    byStage.set(stage, [...(byStage.get(stage) ?? []), e]);
  }
  const gates = LIFECYCLE_STAGES.flatMap((s) => gateByAfter.get(s) ?? []);
  return { stages: LIFECYCLE_STAGES.map((s) => buildStage(s, byStage.get(s) ?? [])), gates };
}
