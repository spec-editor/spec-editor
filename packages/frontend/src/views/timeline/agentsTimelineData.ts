"use client";

/**
 * @implements WID-037
 * @implements WID-038
 * @implements WID-041
 * @implements WID-138
 * @implements WID-140
 *
 * Data of the core Agents timeline (design × dynamic, tab «Agents»): turns
 * the journal into agent-run capsules and the detail fields of every placed
 * item, with core tools only (`journal_query` and the shell's element tree).
 * Only agent runs are items: a run starts at `run/start` and ends at `run/end`,
 * or at `run/aborted` (`aborted` with its reason), or — when neither exists —
 * at `task/done` or `task/failed` of the same task; a run with none of those
 * end events is drawn as `running` only while its loop is live, else up to its
 * last event as `lost`. A run without `run/start` has no start time and is not
 * an item; deployments and incidents are not resolved here. A run with a
 * `parent_run_id` is drawn as a subagent branch on its parent's capsule.
 * The session is `payload.session_id` when the run names one, else the
 * agent that ran it.
 *
 * Run details (log, changes, cost, model) are not part of the bulk query:
 * `useRunDetails` reads one run's events when its capsule is clicked, then
 * appends the run's new events as the journal reports them.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { useSseEvents } from "@/mcp/useSseEvents";
import { fetchElementTree } from "@/mcp/elementList";
import { windowSince } from "@/views/runFacts";
import type { TimelineAgentRunCapsule, TimelineAgentSubagentCall } from "./TimelineCapsules";
import type { TimelineElementDetails } from "./timelineDetails";
import { formatClock } from "./timeZone";
import type { TranscriptRecord } from "./transcriptParser";
import { createModelFormatter, type ModelFormatter } from "./modelFormatter";

/** One journal event as `journal_query` returns it (`src/journal/models.py`). */
export interface AgentsJournalEvent {
  seq?: number;
  ts: string;
  kind: string;
  agent?: string | null;
  run_id?: string | null;
  parent_run_id?: string | null;
  env?: string | null;
  elements?: string[];
  payload?: Record<string, unknown>;
}

/** One row of the shell's element tree — what the «No time» bucket names. */
export interface AgentsTimelineElement {
  id: string;
  title?: string;
  aspect?: string;
  element_type?: string;
  parent?: string | null;
}

/** Detail fields of one placed item plus the element ids it touched — the
 * view turns those into links to the Deliver inspector. */
export interface AgentsItemDetails extends Omit<TimelineElementDetails, "links"> {
  relatedIds: string[];
  /** Set for a run capsule: its details (log, changes, cost, model) open on
   * click. */
  runId?: string;
  /** The subagents' share of a run capsule's cost, in USD. */
  subagentCost?: number;
}

export interface AgentsTimelineData {
  agentRuns: TimelineAgentRunCapsule[];
  details: Map<string, AgentsItemDetails>;
}

// @implements WID-037
export const RUN_KINDS = [
  "run/start",
  "run/end",
  "run/aborted",
  "task/done",
  "task/failed",
  "llm/call-finished",
  "loop/started",
  "loop/stopped",
  "loop/down",
  "loop/up",
] as const;
/** Everything the lanes are built from, in one window query (COM-464). */
export const WINDOW_KINDS = [...RUN_KINDS];
const WINDOW_PAGE_LIMIT = 200;
const RUN_DETAILS_LIMIT = 500;

const SUCCESS = new Set(["ok", "success", "done", "completed", "passed"]);
const FAILED = new Set(["failed", "error", "fail"]);

function parseTs(value: unknown): number | undefined {
  if (typeof value !== "string" || !value) return undefined;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? undefined : ms;
}

function text(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function pidOf(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isInteger(value) && value > 0) return value;
  if (typeof value === "string" && /^\d+$/.test(value.trim())) {
    const n = Number(value.trim());
    return Number.isSafeInteger(n) && n > 0 ? n : undefined;
  }
  return undefined;
}

/** `run/end`'s `outcome`/`status` → the three outcome families the capsule
 * colours know (success / stopped_* / failed). */
export function runOutcome(payload: Record<string, unknown> | undefined): string {
  const raw = text(payload?.outcome) ?? text(payload?.status);
  if (!raw) return "success";
  const value = raw.toLowerCase();
  if (SUCCESS.has(value)) return "success";
  if (FAILED.has(value)) return "failed";
  return value;
}

function taskOutcome(kind: "task/done" | "task/failed", payload: Record<string, unknown>): string {
  if (kind === "task/failed") {
    const raw = text(payload.outcome) ?? text(payload.status);
    if (!raw) return "failed";
    const value = raw.toLowerCase();
    if (FAILED.has(value) || SUCCESS.has(value)) return "failed";
    return value.startsWith("stopped_") ? value : "failed";
  }
  return runOutcome(payload);
}

export function formatDuration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function formatCost(usd: number): string {
  return `$${usd.toFixed(usd > 0 && usd < 0.01 ? 4 : 2)}`;
}

interface RunAcc {
  id: string;
  agent?: string;
  parent?: string;
  session?: string;
  taskId?: string;
  label?: string;
  start?: number;
  lastTs?: number;
  loopPid?: number;
  loopAlive?: boolean;
  loopGone?: boolean;
  replacedByLoopStart?: boolean;
  runEnd?: { ts: number; outcome: string };
  abortedEnd?: { ts: number; reason?: string };
  taskEnd?: { ts: number; outcome: string };
  cost: number;
  model?: string;
  elements: Set<string>;
}

export interface BuildAgentsTimelineInput {
  events: readonly AgentsJournalEvent[];
  elements?: readonly AgentsTimelineElement[];
  /** Left edge of the window: a run that started before it is clipped here. */
  windowStart: number;
  now: number;
  /** Live execution-loop pids (or predicate) when known to the caller (WID-037). */
  liveLoopPids?: Iterable<number>;
  isLoopPidAlive?: (pid: number) => boolean;
}

/** The selected element plus all its descendants, by the tree's `parent` links. */
export function scopeOfElement(selectedId: string, elements: readonly AgentsTimelineElement[]): Set<string> {
  const scope = new Set<string>([selectedId]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const e of elements) {
      if (e.parent && scope.has(e.parent) && !scope.has(e.id)) {
        scope.add(e.id);
        grew = true;
      }
    }
  }
  return scope;
}

// @implements WID-037
export function buildAgentsTimeline({
  events,
  elements: _elements = [],
  windowStart: _windowStart,
  now,
  liveLoopPids,
  isLoopPidAlive,
}: BuildAgentsTimelineInput): AgentsTimelineData {
  const livePids = liveLoopPids !== undefined ? new Set(liveLoopPids) : undefined;
  const kindRank = (kind: string): number => (kind === "run/start" ? 0 : 1);
  const sorted = [...events].sort(
    (a, b) =>
      (parseTs(a.ts) ?? 0) - (parseTs(b.ts) ?? 0) ||
      (a.seq !== undefined && b.seq !== undefined ? a.seq - b.seq : 0) ||
      kindRank(a.kind) - kindRank(b.kind),
  );
  const details = new Map<string, AgentsItemDetails>();

  // ── Agent sessions: runs and their subagents ──
  const runs = new Map<string, RunAcc>();
  const latestRunByTask = new Map<string, RunAcc>();
  const downLoopPids = new Set<number>();
  const runOf = (id: string): RunAcc => {
    let acc = runs.get(id);
    if (!acc) {
      acc = { id, cost: 0, elements: new Set() };
      runs.set(id, acc);
    }
    return acc;
  };

  for (const ev of sorted) {
    const payload = ev.payload ?? {};
    const ts = parseTs(ev.ts);

    if (ev.kind === "loop/stopped") {
      const pid = pidOf(payload.pid ?? payload.loop_pid);
      if (pid !== undefined) {
        downLoopPids.add(pid);
        for (const r of runs.values()) {
          if (r.loopPid === pid && r.start !== undefined && (ts === undefined || ts >= r.start)) {
            r.loopGone = true;
          }
        }
      }
      continue;
    }
    if (ev.kind === "loop/down") {
      const pid = pidOf(payload.pid ?? payload.loop_pid);
      if (pid !== undefined) downLoopPids.add(pid);
      continue;
    }
    if (ev.kind === "loop/up" || ev.kind === "loop/heartbeat") {
      const pid = pidOf(payload.pid ?? payload.loop_pid);
      if (pid !== undefined) downLoopPids.delete(pid);
      continue;
    }
    if (ev.kind === "loop/started" || ev.kind === "loop/restarted") {
      const newPid = pidOf(payload.pid ?? payload.new_pid);
      const oldPid = pidOf(payload.old_pid);
      if (newPid !== undefined) downLoopPids.delete(newPid);
      if (oldPid !== undefined) {
        downLoopPids.add(oldPid);
        for (const r of runs.values()) {
          if (r.loopPid === oldPid && r.start !== undefined && (ts === undefined || ts >= r.start)) {
            r.loopGone = true;
          }
        }
      }
      if (newPid !== undefined) {
        for (const r of runs.values()) {
          if (
            r.loopPid !== undefined &&
            r.loopPid !== newPid &&
            r.start !== undefined &&
            ts !== undefined &&
            r.start < ts
          ) {
            r.replacedByLoopStart = true;
          }
        }
      }
      continue;
    }

    if (ev.kind === "task/done" || ev.kind === "task/failed") {
      const taskId = text(payload.task_id);
      const target =
        (ev.run_id ? runs.get(ev.run_id) : undefined) ??
        (taskId ? latestRunByTask.get(taskId) : undefined);
      if (target && ts !== undefined && (target.start === undefined || ts >= target.start)) {
        for (const id of ev.elements ?? []) target.elements.add(id);
        target.taskEnd ??= { ts, outcome: taskOutcome(ev.kind, payload) };
      }
      continue;
    }

    if (!ev.run_id) continue;
    const run = runOf(ev.run_id);
    run.agent ??= ev.agent ?? undefined;
    if (ev.parent_run_id) run.parent ??= ev.parent_run_id;
    for (const id of ev.elements ?? []) run.elements.add(id);
    if (ts !== undefined) {
      run.lastTs = run.lastTs === undefined ? ts : Math.max(run.lastTs, ts);
    }
    const evLoopPid = pidOf(payload.loop_pid);
    if (evLoopPid !== undefined) run.loopPid ??= evLoopPid;
    if (typeof payload.loop_alive === "boolean") run.loopAlive = payload.loop_alive;

    if (ev.kind === "run/start") {
      if (ts !== undefined) {
        if (run.runEnd && run.runEnd.ts < ts) run.runEnd = undefined;
        if (run.abortedEnd && run.abortedEnd.ts < ts) run.abortedEnd = undefined;
        if (run.taskEnd && run.taskEnd.ts < ts) run.taskEnd = undefined;
        run.lastTs = run.start !== undefined && run.start < ts ? ts : Math.max(run.lastTs ?? ts, ts);
        run.start = ts;
      }
      if (evLoopPid !== undefined) {
        run.loopPid = evLoopPid;
        downLoopPids.delete(evLoopPid);
      }
      run.loopGone = false;
      run.replacedByLoopStart = false;
      const taskId = text(payload.task_id);
      if (taskId) {
        run.taskId = taskId;
        latestRunByTask.set(taskId, run);
      }
      latestRunByTask.set(run.id, run);
      run.label = text(payload.label) ?? taskId ?? run.label;
      run.session = text(payload.session_id) ?? run.session;
      run.model ??= text(payload.model);
    } else if (ev.kind === "run/end") {
      if (ts !== undefined) {
        run.runEnd = { ts, outcome: runOutcome(payload) };
      }
    } else if (ev.kind === "run/aborted") {
      if (ts !== undefined) {
        run.abortedEnd = { ts, reason: text(payload.reason) };
      }
    } else if (ev.kind === "llm/call-finished") {
      const cost = Number(payload.cost_usd);
      if (Number.isFinite(cost)) run.cost += cost;
      run.model = text(payload.model) ?? run.model;
    }
  }

  const loopOwnerOf = (run: RunAcc): RunAcc => {
    let current = run;
    const seen = new Set<string>([run.id]);
    while (
      current.loopPid === undefined &&
      current.loopAlive === undefined &&
      !current.loopGone &&
      current.parent &&
      runs.has(current.parent) &&
      !seen.has(current.parent)
    ) {
      seen.add(current.parent);
      current = runs.get(current.parent)!;
    }
    return current;
  };

  const isRunLoopAlive = (run: RunAcc): boolean => {
    const owner = loopOwnerOf(run);
    const pid = owner.loopPid;
    if (owner.loopGone || (pid !== undefined && downLoopPids.has(pid))) return false;
    if (pid !== undefined) {
      if (isLoopPidAlive) return isLoopPidAlive(pid);
      if (livePids) return livePids.has(pid);
      if (owner.loopAlive !== undefined) return owner.loopAlive;
      if (owner.replacedByLoopStart) return false;
      return true;
    }
    if (owner.loopAlive !== undefined) return owner.loopAlive;
    return true;
  };

  const placedRun = (run: RunAcc): { start: number; end: number; outcome: string; reason?: string } => {
    const start = run.start!;
    if (run.runEnd) {
      return { start, end: Math.max(run.runEnd.ts, start), outcome: run.runEnd.outcome };
    }
    if (run.abortedEnd) {
      return {
        start,
        end: Math.max(run.abortedEnd.ts, start),
        outcome: "aborted",
        ...(run.abortedEnd.reason ? { reason: run.abortedEnd.reason } : {}),
      };
    }
    if (run.taskEnd) {
      return { start, end: Math.max(run.taskEnd.ts, start), outcome: run.taskEnd.outcome };
    }
    if (!isRunLoopAlive(run)) {
      const last = run.lastTs ?? start;
      return { start, end: Math.max(last, start), outcome: "lost" };
    }
    return { start, end: Math.max(now, start), outcome: "running" };
  };
  /** The capsule a subagent hangs from: its nearest ancestor present in the window. */
  const capsuleOf = (run: RunAcc): RunAcc => {
    let current = run;
    const seen = new Set<string>([run.id]);
    while (current.parent && runs.has(current.parent) && !seen.has(current.parent)) {
      seen.add(current.parent);
      current = runs.get(current.parent)!;
    }
    return current;
  };

  const calls = new Map<string, TimelineAgentSubagentCall[]>();
  const agentRuns: TimelineAgentRunCapsule[] = [];
  for (const run of runs.values()) {
    if (run.start === undefined) continue;
    const span = placedRun(run);
    const parent = capsuleOf(run);
    if (parent !== run) {
      calls.set(parent.id, [
        ...(calls.get(parent.id) ?? []),
        {
          id: run.id,
          start: span.start,
          end: span.end,
          outcome: span.outcome,
          ...(span.reason ? { reason: span.reason } : {}),
          label: run.label ?? run.agent ?? run.id,
          model: run.model,
        },
      ]);
      continue;
    }
    agentRuns.push({
      id: run.id,
      role: run.agent ?? "agent",
      session: run.session ?? run.agent ?? run.id,
      start: span.start,
      end: span.end,
      outcome: span.outcome,
      ...(span.reason ? { reason: span.reason } : {}),
      label: run.label ?? run.id,
      model: run.model,
    });
  }
  for (const capsule of agentRuns) {
    const run = runs.get(capsule.id)!;
    const subagents = calls.get(capsule.id);
    if (subagents) capsule.subagentCalls = subagents;
    const subagentCost = (subagents ?? []).reduce((sum, c) => sum + (runs.get(c.id)?.cost ?? 0), 0);
    const cost = run.cost + subagentCost;
    details.set(capsule.id, {
      id: capsule.id,
      what: capsule.label,
      kind: "run",
      elementId: [...run.elements][0],
      who: run.agent,
      duration: formatDuration(capsule.end - capsule.start),
      outcome: capsule.outcome,
      ...(capsule.reason ? { reason: capsule.reason } : {}),
      cost: cost > 0 ? formatCost(cost) : undefined,
      model: run.model,
      relatedIds: [...run.elements],
      runId: capsule.id,
      subagentCost,
    });
  }

  return { agentRuns, details };
}

export interface AgentsTimelineState {
  data: AgentsTimelineData | null;
  error: string | null;
  windowStart: number;
  /** "Now" of the load — the right edge of the window. */
  windowEnd: number;
  /** The element tree rows, to scope runs to a selected element's subtree. */
  elements: readonly AgentsTimelineElement[];
  /** Set only when the window could not be read in full: the time (ms) the
   * shown data starts from. */
  truncatedFrom: number | null;
}

/** Reads the compact pages of the window's run events by `min_seq`, up to the last page.
 * @implements WID-138
 * @implements REQ-392 — stop at the last page, at the page that reaches the window end
 * (later pages lie outside the window), or when a cut page gives no seq to resume from.
 * @implements REQ-435 */
async function readWindowEvents(
  mcp: ReturnType<typeof useMcp>,
  since: string | undefined,
  windowEnd: number,
): Promise<{ events: AgentsJournalEvent[]; complete: boolean }> {
  const events: AgentsJournalEvent[] = [];
  let minSeq = 0;
  for (;;) {
    const page = await mcp.callToolJson<{ events?: AgentsJournalEvent[]; error?: string; truncated?: boolean }>("journal_query", {
      kinds: WINDOW_KINDS,
      ...(since ? { since_ts: since } : {}),
      ...(minSeq ? { min_seq: minSeq } : {}),
      order: "asc",
      limit: WINDOW_PAGE_LIMIT,
      fields: "summary",
    });
    if (page.error) throw new Error(page.error);
    const batch = page.events ?? [];
    events.push(...batch);
    if (!page.truncated) return { events, complete: true };
    // Pages are ascending: once one reaches the window end, the window is read in full.
    const lastTs = batch.length ? parseTs(batch[batch.length - 1].ts) : undefined;
    if (lastTs !== undefined && lastTs >= windowEnd) return { events, complete: true };
    const last = batch.length ? batch[batch.length - 1].seq : undefined;
    // A cut page that gives no seq to resume from cannot be read further.
    if (typeof last !== "number" || last < minSeq) return { events, complete: false };
    minSeq = last + 1;
  }
}

/** Loads the window's compact journal slice independently of the element tree.
 * @implements WID-040 — the feed is queried since the selected window's start.
 * @implements REQ-214 — bounded summaries; tree loading never blocks the diagram. */
export function useAgentsTimelineData(window: string): AgentsTimelineState {
  const mcp = useMcp();
  const [state, setState] = useState<AgentsTimelineState & { window?: string }>({ data: null, error: null, windowStart: 0, windowEnd: 0, elements: [], truncatedFrom: null });
  useEffect(() => {
    let live = true;
    const now = Date.now();
    // "all" has no lower bound: the axis then starts at the first run in the store.
    const isAll = window === "all";
    const since = isAll ? undefined : windowSince(window, now);
    let windowStart = since ? Date.parse(since) : now;
    setState({ data: null, error: null, windowStart, windowEnd: now, elements: [], truncatedFrom: null });
    (async () => {
      const tree = fetchElementTree<{ elements?: AgentsTimelineElement[] }>(mcp).catch(() => ({ elements: [] }));
      const journal = await readWindowEvents(mcp, since, now);
      const elements: AgentsTimelineElement[] = [];
      if (!live) return;
      if (isAll) {
        const times = journal.events.map((ev) => parseTs(ev.ts)).filter((t): t is number => t !== undefined);
        if (times.length) windowStart = Math.min(...times);
      }
      const data = buildAgentsTimeline({
        events: journal.events,
        elements,
        windowStart,
        now,
      });
      const firstTs = journal.events.map((ev) => parseTs(ev.ts)).filter((t): t is number => t !== undefined);
      const truncatedFrom = journal.complete ? null : firstTs.length ? Math.min(...firstTs) : windowStart;
      setState({ data, error: null, windowStart, windowEnd: now, elements, truncatedFrom, window });
      // The shell shares this read with its sidebar. Only subtree filtering
      // needs it; links are already identified by the events themselves.
      void tree.then((result) => {
        if (live) setState((current) => ({ ...current, elements: result.elements ?? [] }));
      }).catch(() => undefined);
    })().catch((e: unknown) => {
      if (live) setState({ data: null, error: e instanceof Error ? e.message : String(e), windowStart, windowEnd: now, elements: [], truncatedFrom: null, window });
    });
    return () => {
      live = false;
    };
  }, [mcp, window]);
  // A just-changed window must not render the previous window's axis.
  if (state.window !== window) return { data: null, error: null, windowStart: 0, windowEnd: 0, elements: [], truncatedFrom: null };
  return state;
}

// ── Run details: log, changes, cost, model ──

export interface RunDetails {
  log: string[];
  changes: string[];
  cost: number;
  models: string[];
  /** The model of the last finished call, else of the run's start. */
  latestModel?: string;
}

const rawModelFormatter = createModelFormatter([]);

function logLine(ev: AgentsJournalEvent, formatModel: ModelFormatter, utc = false): string {
  const p = ev.payload ?? {};
  const time = parseTs(ev.ts);
  const at = time === undefined ? ev.ts : formatClock(time, utc);
  const summary =
    text(p.label) ??
    text(p.message) ??
    text(p.text) ??
    text(p.tool) ??
    (ev.kind === "llm/call-finished" ? [formatModel(text(p.model)), p.cost_usd !== undefined ? formatCost(Number(p.cost_usd)) : undefined].filter(Boolean).join(" ") : undefined) ??
    text(p.reason) ??
    text(p.status) ??
    text(p.outcome) ??
    (ev.elements ?? []).join(", ");
  return `${at} ${ev.kind}${summary ? ` — ${summary}` : ""}`;
}

/**
 * @implements WID-140 — format structured model fields before composing log lines.
 * @implements WID-117 — the models of the run's start event and its finished model calls.
 */
export function buildRunDetails(events: readonly AgentsJournalEvent[], formatModel = rawModelFormatter): RunDetails {
  const changes = new Set<string>();
  const models = new Set<string>();
  let cost = 0;
  let latestModel: string | undefined;
  for (const ev of events) {
    const p = ev.payload ?? {};
    if (ev.kind === "element/changed") for (const id of ev.elements ?? []) changes.add(id);
    if (ev.kind === "llm/call-finished") {
      const c = Number(p.cost_usd);
      if (Number.isFinite(c)) cost += c;
    }
    const model = text(p.model);
    if (model && (ev.kind === "llm/call-finished" || ev.kind === "run/start")) {
      models.add(model);
      latestModel = ev.kind === "llm/call-finished" ? model : (latestModel ?? model);
    }
  }
  return { log: events.map((ev) => logLine(ev, formatModel)), changes: [...changes], cost, models: [...models], latestModel };
}

/** The open run's events: read once, then only those after the last shown
 * `seq` whenever the journal reports an event of this run. Shown events are
 * never cleared for the same run; a new formatter only re-labels them.
 * @implements CON-212 */
export function useRunDetails(runId: string, formatModel = rawModelFormatter): { details: RunDetails | null; error: string | null } {
  const mcp = useMcp();
  const [state, setState] = useState<{ runId: string; events: AgentsJournalEvent[] | null; error: string | null }>({ runId, events: null, error: null });
  const pullRef = useRef<(() => void) | null>(null);
  useSseEvents({
    onJournalEvent: (event) => {
      if (event.run_id === runId) pullRef.current?.();
    },
    // Events sent while the stream was down are read on reconnect.
    onConnected: () => pullRef.current?.(),
  });
  useEffect(() => {
    let live = true;
    let reading = false;
    let again = false;
    let nextSeq = 0;
    let shown: AgentsJournalEvent[] | null = null;
    const read = async () => {
      for (;;) {
        const page = await mcp.callToolJson<{ events?: AgentsJournalEvent[]; error?: string; truncated?: boolean }>("journal_query", {
          run_id: runId,
          ...(nextSeq ? { min_seq: nextSeq } : {}),
          order: "asc",
          limit: RUN_DETAILS_LIMIT,
          fields: "summary",
        });
        if (!live) return;
        if (page.error) throw new Error(page.error);
        const batch = page.events ?? [];
        if (!shown || batch.length) {
          shown = [...(shown ?? []), ...batch];
          setState({ runId, events: shown, error: null });
        }
        const last = batch.length ? batch[batch.length - 1].seq : undefined;
        if (typeof last !== "number" || last < nextSeq) return;
        nextSeq = last + 1;
        if (!page.truncated) return;
      }
    };
    const pull = () => {
      if (reading) {
        again = true;
        return;
      }
      reading = true;
      read()
        .catch((e: unknown) => {
          // A failed follow-up read keeps what is shown; the next event retries.
          if (live && !shown) setState({ runId, events: null, error: e instanceof Error ? e.message : String(e) });
        })
        .finally(() => {
          reading = false;
          if (again && live) {
            again = false;
            pull();
          }
        });
    };
    pullRef.current = pull;
    pull();
    return () => {
      live = false;
      pullRef.current = null;
    };
  }, [mcp, runId]);
  // A just-changed run must not render the previous run's details.
  const current = state.runId === runId ? state : null;
  const events = current?.events;
  const details = useMemo(() => (events ? buildRunDetails(events, formatModel) : null), [events, formatModel]);
  return { details, error: current?.error ?? null };
}

/** The run's transcript, read on demand with `run_transcript_get {run_id}`
 * (CON-113): `load` is called by the Full log / Prompt tab, not on click. */
export function useRunTranscript(runId: string, enabled: boolean): {
  records: TranscriptRecord[] | null;
  error: string | null;
} {
  const mcp = useMcp();
  const [state, setState] = useState<{ records: TranscriptRecord[] | null; error: string | null }>({
    records: null,
    error: null,
  });
  useEffect(() => {
    setState({ records: null, error: null });
  }, [runId]);
  useEffect(() => {
    if (!enabled || state.records || state.error) return;
    let live = true;
    // @implements REQ-214 — large prompts/logs travel in lossless bounded chunks.
    const load = async () => {
      let offset: number | null = 0;
      let encoded = "";
      while (offset !== null) {
        const page: { chunk: string; next_offset: number | null; error?: string } = await mcp.callToolJson("run_transcript_get", { run_id: runId, chunk_offset: offset });
        if (!live) return { records: [] };
        if (page.error) throw new Error(page.error);
        if (typeof page.chunk !== "string" || (page.next_offset !== null && !(page.next_offset > offset))) {
          throw new Error("Invalid transcript chunk");
        }
        encoded += page.chunk;
        offset = page.next_offset;
      }
      return JSON.parse(encoded) as { records?: TranscriptRecord[]; error?: string };
    };
    load()
      .then((r) =>
        live &&
        setState(r.error ? { records: null, error: r.error } : { records: r.records ?? [], error: null }),
      )
      .catch((e: unknown) => live && setState({ records: null, error: e instanceof Error ? e.message : String(e) }));
    return () => {
      live = false;
    };
  }, [mcp, runId, enabled, state.records, state.error]);
  return state;
}
