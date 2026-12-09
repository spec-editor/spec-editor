"use client";

/**
 * @implements WID-092
 * @implements WID-102
 * @implements REQ-190
 * @implements REQ-507
 * @implements CON-151 — attention only when the owner has an action; its text names that action.
 *
 * Shared pipeline data layer: the `useTool` read hook, row helpers and the single
 * state derivation used by the app-bar chip (WID-091) and the Agents header
 * (WID-092, `views/timeline/AgentsPipelineHeader.tsx`). The popup dialog is gone.
 */
import { useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import { uiText } from "@/config/uiPresentation";
import { readWithDeadline } from "@/mcp/readDeadline";
import { formatWhen } from "@/views/board/DeliveryColumns";

type Rec = Record<string, unknown>;
export type Block<T> = { state: "loading" } | { state: "error"; reason: string } | { state: "ok"; data: T };

export const rows = (v: unknown): Rec[] =>
  Array.isArray(v) ? v.filter((x): x is Rec => typeof x === "object" && x !== null) : [];
/** agent_health answers `agents` keyed by agent id; the key becomes the row's id/role (WID-091). */
export const agentRows = (v: unknown): Rec[] =>
  Array.isArray(v)
    ? rows(v)
    : v && typeof v === "object"
      ? Object.entries(v as Rec)
          .filter(([, a]) => typeof a === "object" && a !== null)
          .map(([id, a]) => ({ id, role: id, ...(a as Rec) }))
      : [];
export const text = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : "—");
export const pct = (v: unknown) => (typeof v === "number" ? `${Math.round(v <= 1 ? v * 100 : v)}%` : "—");
export const when = (v: unknown) => {
  const t = typeof v === "string" ? Date.parse(v) : NaN;
  return Number.isNaN(t) ? "—" : formatWhen(new Date(t).toISOString());
};

/** The reason and fix hint shown instead of a bare "Data unavailable" (REQ-190). */
export const unavailable = (what: string, b: { reason: string }) =>
  uiText("readUnavailable", { what, reason: b.reason });

/** Many journal events inside this window cause one re-read. */
const JOURNAL_COALESCE_MS = 1000;

export type JournalEventFilter = readonly string[] | ((event: JournalSseEvent) => boolean);

/**
 * Journal event kinds that can change `registry_get` (`fields: "timeline"`) (REQ-507).
 * Entries ending in `/` match any event kind with that namespace prefix; all other
 * entries match an exact kind. High-frequency runtime events (`run/*`, `tool/*`,
 * `llm/*`, `agent/heartbeat`, `element/changed`, `config/version`, etc.) are excluded.
 *
 * @implements REQ-507
 */
export const REGISTRY_JOURNAL_KINDS: readonly string[] = [
  "registry/",
  "role/",
  "agent/changed",
  "agent/created",
  "agent/updated",
  "agent/deleted",
  "agent/paused",
  "agent/resumed",
  "methodology/changed",
  "routing/updated",
  "plugins/loaded",
];

type ToolListener = {
  onData: (data: Rec) => void;
  onError: (reason: string) => void;
  reuseMs: number;
};

type ToolChannel = {
  listeners: Set<ToolListener>;
  timer: ReturnType<typeof setTimeout> | null;
  /** Last answer received while this screen's readers have been mounted. */
  liveData: Rec | null;
};

const inFlight = new WeakMap<object, Map<string, Promise<Rec>>>();
/** Last answer per MCP client, tool and arguments, with the time it arrived. */
const answers = new WeakMap<object, Map<string, { at: number; data: Rec }>>();
/** Mounted `useTool` subscribers and shared journal re-read timer per MCP client, tool and arguments (REQ-507). */
const channels = new WeakMap<object, Map<string, ToolChannel>>();

function toolKey(name: string, args: Rec): string {
  return `${name}:${JSON.stringify(args)}`;
}

function getChannel(mcp: object, key: string): ToolChannel {
  let byKey = channels.get(mcp);
  if (!byKey) {
    byKey = new Map();
    channels.set(mcp, byKey);
  }
  let channel = byKey.get(key);
  if (!channel) {
    channel = { listeners: new Set(), timer: null, liveData: null };
    byKey.set(key, channel);
  }
  return channel;
}

function parseToolAnswer(name: string, r: unknown): { ok: true; data: Rec } | { ok: false; reason: string } {
  if (!r || typeof r !== "object" || Array.isArray(r)) return { ok: false, reason: `${name} returned no data object` };
  const rec = r as Rec;
  if (rec.error || rec.status === "error") return { ok: false, reason: String(rec.error ?? rec.message ?? `${name} failed`) };
  return { ok: true, data: rec };
}

function errorReason(e: unknown): string {
  return e instanceof Error && e.message ? e.message : "the request failed";
}

function matchesJournalEvent(event: JournalSseEvent | undefined, filter: JournalEventFilter | undefined): boolean {
  if (!filter) return true;
  if (!event) return false;
  if (typeof filter === "function") return filter(event);
  const kind = event.kind;
  if (typeof kind !== "string" || !kind) return false;
  return filter.some((pattern) => (pattern.endsWith("/") ? kind.startsWith(pattern) : kind === pattern));
}

/**
 * One in-flight call per tool and arguments: panels mounting together at load share it (REQ-099).
 * With `reuseMs` > 0, an answer younger than that is returned without a call, so a reader
 * mounting after the first answer (the Agents header after the app-bar chip) does not re-read.
 * Each fresh answer updates the shared cache and notifies every mounted `useTool` reader of the
 * same tool and arguments (REQ-507).
 *
 * @implements REQ-099
 * @implements REQ-507
 */
export function sharedToolRead(mcp: ReturnType<typeof useMcp>, name: string, args: Rec = {}, reuseMs = 0, signal?: AbortSignal): Promise<Rec> {
  const key = toolKey(name, args);
  const recent = answers.get(mcp)?.get(key);
  if (reuseMs > 0 && recent) {
    const age = Date.now() - recent.at;
    if (age >= 0 && age < reuseMs) return Promise.resolve(recent.data);
  }
  if (!inFlight.has(mcp)) inFlight.set(mcp, new Map());
  const pending = inFlight.get(mcp)!;
  const known = pending.get(key);
  if (known) return known;
  const call = readWithDeadline(mcp.callToolJson<Rec>(name, args, { timeoutMs: PIPELINE_TIMEOUT_MS, signal }), name, PIPELINE_TIMEOUT_MS, signal);
  // An aborted or replaced read must not keep serving later callers, nor overwrite a newer answer.
  const clear = () => void (pending.get(key) === call && pending.delete(key));
  pending.set(key, call);
  call.then((data) => {
    const current = pending.get(key) === call;
    clear();
    // A body that only reports an error is not an answer to reuse.
    const parsed = parseToolAnswer(name, data);
    if (!current || !parsed.ok) return;
    if (!answers.has(mcp)) answers.set(mcp, new Map());
    answers.get(mcp)!.set(key, { at: Date.now(), data: parsed.data });
    const channel = channels.get(mcp)?.get(key);
    if (channel) {
      channel.liveData = parsed.data;
      for (const listener of [...channel.listeners]) listener.onData(parsed.data);
    }
  }, clear);
  return call;
}

/** Milliseconds since the last shared answer of this tool and arguments; Infinity before the first. */
function answerAge(mcp: object, name: string, args: Rec): number {
  const recent = answers.get(mcp)?.get(toolKey(name, args));
  if (!recent) return Infinity;
  const age = Date.now() - recent.at;
  return age >= 0 ? age : Infinity;
}

/** Coalesce journal-triggered re-reads into one shared read per (mcp, tool, args) (REQ-507). */
function scheduleChannelReload(mcp: ReturnType<typeof useMcp>, name: string, args: Rec): void {
  const key = toolKey(name, args);
  const channel = channels.get(mcp)?.get(key);
  if (!channel || channel.listeners.size === 0 || channel.timer) return;
  const fire = () => {
    channel.timer = null;
    if (channel.listeners.size === 0) return;
    let reuseMs = 0;
    for (const listener of channel.listeners) {
      if (listener.reuseMs > reuseMs) reuseMs = listener.reuseMs;
    }
    const wait = reuseMs - answerAge(mcp, name, args);
    if (wait > 0) {
      channel.timer = setTimeout(fire, wait);
      return;
    }
    sharedToolRead(mcp, name, args, 0)
      .then((r) => {
        const parsed = parseToolAnswer(name, r);
        if (!parsed.ok) {
          channel.liveData = null;
          for (const listener of [...channel.listeners]) listener.onError(parsed.reason);
        }
      })
      .catch((e) => {
        channel.liveData = null;
        const reason = errorReason(e);
        for (const listener of [...channel.listeners]) listener.onError(reason);
      });
  };
  channel.timer = setTimeout(fire, JOURNAL_COALESCE_MS);
}

/**
 * Re-reads on pushed journal events (SSE) instead of polling; one read per burst.
 * `reuseMs` lets the read at mount take a recent answer of another reader, and a
 * journal re-read waits until the shared answer is that old, so journal events
 * during load do not repeat the call (REQ-099).
 * `journalKinds` restricts journal re-reads to events that can change this tool's
 * answer; unrelated events cause no read, and all mounted readers of the same tool
 * and arguments share one read and one answer at mount and on re-reads (REQ-507).
 *
 * @implements REQ-099
 * @implements REQ-507
 */
export function useTool(name: string, args: Rec = {}, enabled = true, reuseMs = 0, journalKinds?: JournalEventFilter): Block<Rec> {
  const mcp = useMcp();
  const [block, setBlock] = useState<Block<Rec>>({ state: "loading" });
  const key = toolKey(name, args);
  const argsRef = useRef(args);
  argsRef.current = args;
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const journalKindsRef = useRef(journalKinds);
  journalKindsRef.current = journalKinds;

  useSseEvents({
    onJournalEvent: (event) => {
      if (!enabledRef.current) return;
      if (!matchesJournalEvent(event, journalKindsRef.current)) return;
      scheduleChannelReload(mcp, name, argsRef.current);
    },
  });

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const channel = getChannel(mcp, key);
    const setOk = (data: Rec) => {
      if (alive) setBlock((prev) => (prev.state === "ok" && prev.data === data ? prev : { state: "ok", data }));
    };
    const listener: ToolListener = {
      onData: setOk,
      onError: (reason) => alive && setBlock({ state: "error", reason }),
      reuseMs,
    };
    channel.listeners.add(listener);
    if (channel.liveData) {
      setOk(channel.liveData);
    } else {
      setBlock({ state: "loading" });
      sharedToolRead(mcp, name, argsRef.current, reuseMs)
        .then((r) => {
          const parsed = parseToolAnswer(name, r);
          if (!parsed.ok) throw new Error(parsed.reason);
          channel.liveData = parsed.data;
          setOk(parsed.data);
        })
        .catch((e) => alive && setBlock({ state: "error", reason: errorReason(e) }));
    }
    return () => {
      alive = false;
      channel.listeners.delete(listener);
      if (channel.listeners.size === 0) {
        if (channel.timer) clearTimeout(channel.timer);
        channel.timer = null;
        channels.get(mcp)?.delete(key);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mcp, key, enabled, reuseMs]);
  return block;
}

export const PIPELINE_TIMEOUT_MS = 10000;
export type PipelineState = "pending" | "stopped" | "paused" | "attention" | "normal" | "nodata" | "restarting";

const LABELS = { pending: "pipelineLabelPending", nodata: "pipelineLabelNodata", stopped: "pipelineLabelStopped", paused: "pipelineLabelPaused", attention: "pipelineLabelAttention", restarting: "pipelineLabelRestarting", normal: "pipelineLabelNormal" } as const;

export function pipelineLabel(state: PipelineState): string {
  return uiText(LABELS[state]);
}

/** Revision the server is restarting to after a blue promotion (COM-933), from `pipeline_status.restarting_to`; null when not restarting. */
export function restartingTo(status: Block<Rec>): string | null {
  if (status.state !== "ok") return null;
  const r = status.data.restarting_to;
  return typeof r === "string" && r !== "" ? r : null;
}

/**
 * @implements COM-2621
 * Lifecycle state and the running warm-up step with its elapsed time, from `pipeline_status.lifecycle`:
 * `starting — restore_projections (12 s)`; null when the answer carries no lifecycle.
 */
export function lifecycleLine(status: Block<Rec>): string | null {
  if (status.state !== "ok") return null;
  const l = status.data.lifecycle as Rec | null | undefined;
  if (!l || typeof l.state !== "string") return null;
  const step = typeof l.step === "string" && l.step !== "" ? l.step : null;
  // A polled answer (REQ-393) drops the ticking seconds and keeps the step's start epoch.
  const seconds = typeof l.step_elapsed_s === "number" ? l.step_elapsed_s
    : typeof l.step_started_at === "number" ? Math.max(0, Math.floor(Date.now() / 1000 - l.step_started_at)) : null;
  const elapsed = seconds === null ? "" : ` (${seconds} s)`;
  return step ? `${l.state} — ${step}${elapsed}` : l.state;
}

/** Pure derivation (WID-091) from the one `pipeline_status` answer; `timedOut` means no answer arrived within the timeout. */
export function derivePipelineState(status: Block<Rec>, timedOut: boolean): PipelineState {
  return derivePipeline(status, timedOut).state;
}

/**
 * Single state derivation shared by the app-bar chip and the Agents header strip (WID-091, WID-092):
 * state plus the reason for that state, including pending and unreadable data.
 */
export function derivePipeline(status: Block<Rec>, timedOut: boolean): { state: PipelineState; reason: string } {
  if (status.state === "error") return { state: "nodata", reason: unavailable("Pipeline status", status) };
  if (status.state !== "ok") return { state: timedOut ? "nodata" : "pending", reason: timedOut
    ? uiText("pipelineTimeoutReason")
    : uiText("pipelinePendingReason") };
  const d = status.data;
  if (restartingTo(status)) return { state: "restarting", reason: uiText("pipelineRestartingReason", { revision: restartingTo(status)! }) };
  if (typeof d.engine_running !== "boolean" || !d.roles || typeof d.roles !== "object" || Array.isArray(d.roles)) {
    return { state: "nodata", reason: uiText("pipelineMissingState") };
  }
  // REQ-190: liveness of the current engine run (pipeline_status engine_since), never past sweep counts.
  const last = typeof d.engine_last_heartbeat === "string" ? d.engine_last_heartbeat : null;
  const liveness = d.engine_running && typeof d.engine_since === "string" && last
    ? ` ${uiText("pipelineRunningSince", { since: d.engine_since, last })}`
    : !d.engine_running && last ? ` ${uiText("pipelineStoppedSince", { last })}` : "";
  if (d.engine_running === false) {
    const down = d.execution_loop_down as Rec | null | undefined;
    return { state: "stopped", reason: (down
      ? uiText("pipelineLoopDown", { detail: `${down.reason ? `: ${down.reason}` : ""}${down.ts ? ` since ${down.ts}` : ""}` })
      : uiText("pipelineEngineStopped")) + liveness };
  }
  const live = runningPipeline(d);
  return { ...live, reason: live.reason + liveness };
}

/** State and reason while the engine runs: paused roles, account and heartbeat problems, or normal. */
function runningPipeline(d: Rec): { state: PipelineState; reason: string } {
  const working = Object.values((d.roles as Rec | undefined) ?? {}).some((v) => v === "working");
  const paused = d.paused_roles && typeof d.paused_roles === "object" ? Object.entries(d.paused_roles as Rec) : [];
  if (paused.length > 0) {
    const why = paused.map(([role, reason]) => `${role}: ${String(reason)}`).join("; ");
    return { state: working ? "attention" : "paused", reason: uiText("pipelinePausedReason", { reason: why }) };
  }
  if (d.pool_parked === true) return { state: "attention", reason: uiText("pipelinePoolParkedReason") };
  // CON-151: roles without an account or model are role configuration, not an owner action; they never set attention.
  // COM-1383: running roles silent for 10 min or more, named with the heartbeat age.
  const silent = Array.isArray(d.roles_without_heartbeat) ? (d.roles_without_heartbeat as Rec[]) : [];
  if (silent.length > 0) {
    const names = silent.map((s) => `${String(s.role)} (${Math.round(Number(s.age_seconds) / 60)} min)`);
    return { state: "attention", reason: uiText("pipelineSilentReason", { roles: names.join(", ") }) };
  }
  if (d.stand_stale === true) return { state: "attention", reason: uiText("pipelineStandStaleReason") };
  return { state: "normal", reason: working ? uiText("pipelineWorkingReason") : uiText("pipelineIdleReason") };
}

/** Indicator state from the one light `pipeline_status` read, made on every screen (WID-091, WID-102); never agent_health, pool_records_get or economy_get. */
export function usePipelineState(): { state: PipelineState; reason: string; lastAnswerAt: Date | null; restart: string | null; restartingTo: string | null; lifecycle: string | null } {
  // REQ-099: the chip and the Agents header mount at different times; one pipeline_status read serves both.
  const status = useTool("pipeline_status", {}, true, PIPELINE_TIMEOUT_MS);
  const [timedOut, setTimedOut] = useState(false);
  const [lastAnswerAt, setLast] = useState<Date | null>(null);
  useEffect(() => {
    const t = setTimeout(() => setTimedOut(true), PIPELINE_TIMEOUT_MS);
    return () => clearTimeout(t);
  }, []);
  const ok = status.state === "ok";
  useEffect(() => {
    if (ok) setLast(new Date());
  }, [ok, status]);
  const lr = ok ? (status.data.last_restart as Rec | null | undefined) : null;
  const restart = lr && lr.reason === "health_probe_failed"
    ? `restarted: health_probe_failed (${text(lr.probe)}, ${text(lr.failures)} failed in a row)`
    : null;
  const since = ok ? status.data.starting_since : null;
  const starting = typeof since === "number" ? `starting since ${since} s` : null;
  const derived = derivePipeline(status, timedOut && !ok);
  return { state: derived.state, reason: derived.reason, lastAnswerAt, restart: restart ?? starting, restartingTo: restartingTo(status), lifecycle: lifecycleLine(status) };
}
