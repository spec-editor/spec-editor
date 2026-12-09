"use client";

/**
 * Run-time facts for the run × image view: per element, the events seen in
 * the observation window and whether acceptance passed on a live run. The two
 * confirmation signs of the tab «Trace» are read from these.
 *
 * @implements SCR-009
 * @implements CON-039
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import type { McpClient } from "@/mcp/McpClient";

export interface RunFact {
  /** Sign (a): events in the window that show the code ran (acceptance verdicts not counted). */
  events: number;
  acceptedLive: boolean;
  /** Run that carried the passed live acceptance (evidence of sign b). */
  runId?: string;
  /** Run of the latest event of the element in the window. */
  lastRunId?: string;
  /** Time of the latest event of the element in the window. */
  lastTs?: string;
}
export type RunFacts = Map<string, RunFact>;
export type RunSign = "events" | "accepted";
export const ALL_RUN_SIGNS: ReadonlySet<RunSign> = new Set<RunSign>(["events", "accepted"]);

const VERIFY_KINDS = new Set(["task/verify", "evaluation/run", "gate/decision"]);
const UNITS: Record<string, number> = { h: 3600e3, d: 86400e3, w: 604800e3 };

interface JournalEventLike {
  kind: string;
  env?: string | null;
  elements?: string[];
  payload?: Record<string, unknown>;
  run_id?: string | null;
  ts?: string;
}

export function windowSince(window: string, now = Date.now()): string {
  const m = /^(\d+)([hdw])$/.exec(window) ?? /^(\d+)([hdw])$/.exec("24h")!;
  return new Date(now - Number(m[1]) * UNITS[m[2]]).toISOString();
}

const later = (a?: string, b?: string): string | undefined => (!a ? b : !b ? a : a > b ? a : b);

/** @implements WID-098 — sign (a) counts events of the code running; sign (b) a passed live acceptance. */
export function buildRunFacts(events: JournalEventLike[]): RunFacts {
  const facts: RunFacts = new Map();
  for (const ev of events) {
    const p = ev.payload ?? {};
    const verdict = String(p.verdict ?? p.result ?? p.decision ?? "");
    const passed =
      VERIFY_KINDS.has(ev.kind) &&
      !!ev.env &&
      /^(pass|passed|ok|accepted|approved)$/i.test(verdict) &&
      !((p.failed_ac as unknown[] | undefined)?.length);
    for (const id of ev.elements ?? []) {
      const f: RunFact = facts.get(id) ?? { events: 0, acceptedLive: false };
      if (!VERIFY_KINDS.has(ev.kind)) f.events += 1;
      const ts = later(f.lastTs, ev.ts);
      if (ts) f.lastTs = ts;
      const evRun = ev.run_id ?? p.run_id;
      if (evRun && ts === ev.ts) f.lastRunId = String(evRun);
      if (passed) {
        f.acceptedLive = true;
        const run = ev.run_id ?? p.run_id;
        if (run) f.runId = String(run);
      }
      facts.set(id, f);
    }
  }
  return facts;
}

/** True when the element carries at least one of the enabled signs. */
export function hasRunSign(fact: RunFact | undefined, signs: ReadonlySet<RunSign>): boolean {
  if (!fact) return false;
  return (signs.has("events") && fact.events > 0) || (signs.has("accepted") && fact.acceptedLive);
}

/** Events of the window one screen load reads. */
const RUN_FACTS_LIMIT = 400;

/** Read a bounded sample of the fixed observation window.
 * @implements CON-039 @implements REQ-239
 * @implements REQ-392 — one compact, limited read per screen load.
 * @implements REQ-099 — the screen calls journal_query once at load.
 */
export async function loadRunFacts(mcp: Pick<McpClient, "callToolJson">, window: string, signal?: AbortSignal): Promise<RunFacts> {
  const now = Date.now();
  const bounds = { since_ts: windowSince(window, now), until_ts: new Date(now).toISOString() };
  const result = await mcp.callToolJson<{ events: JournalEventLike[] }>(
    "journal_query",
    { ...bounds, order: "asc", fields: "summary", limit: RUN_FACTS_LIMIT },
    { signal },
  );
  signal?.throwIfAborted();
  return buildRunFacts(result.events);
}

export function useRunFacts(window: string): RunFacts | null {
  const mcp = useMcp();
  const [facts, setFacts] = useState<RunFacts | null>(null);
  useEffect(() => {
    let live = true;
    const controller = new AbortController();
    setFacts(null);
    loadRunFacts(mcp, window, controller.signal)
      .then((r) => live && setFacts(r))
      .catch(() => live && setFacts(new Map()));
    return () => {
      live = false;
      controller.abort();
    };
  }, [mcp, window]);
  return facts;
}
