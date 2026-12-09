"use client";

/**
 * @implements WID-067
 *
 * The live agent-activity source shared by every consumer of `Agents/Log`
 * (`components/Agents/Log.tsx`) — the Workspace agents panel (WID-067) and,
 * later, the Agents section's own inspector (SCR-014, WID-050) — so both
 * read the same journal-derived stream instead of each opening a parallel,
 * differently-folded one. Tails the same `journal_event` SSE channel
 * `useSseEvents` already exposes (`mcp/useSseEvents.ts`), normalizes each
 * event with `domain/agent-activity.ts`'s `normalizeJournalEvent`, and folds
 * it into a per-agent `ActivityEntry[]` feed with that module's
 * `projectActivityFeed` — bucketed by `JournalSseEvent.agent` so a caller
 * can filter to one agent (or all of them) without re-deriving the feed.
 */
import { useMemo, useState } from "react";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import {
  normalizeJournalEvent,
  projectActivityFeed,
  type ActivityEntry,
  type AgentActivityRecord,
} from "@/domain/agent-activity";

const UNKNOWN_AGENT = "unknown";

export interface AgentActivityStreamState {
  /** Agent ids seen so far, in first-seen order. */
  agents: readonly string[];
  entriesByAgent: Readonly<Record<string, readonly ActivityEntry[]>>;
}

/** React binding for the live, per-agent activity feed described above. */
export function useAgentActivityStream(): AgentActivityStreamState {
  const [recordsByAgent, setRecordsByAgent] = useState<Record<string, AgentActivityRecord[]>>({});

  useSseEvents({
    onJournalEvent: (event: JournalSseEvent) => {
      const record = normalizeJournalEvent({
        seq: event.seq,
        ts: event.ts,
        kind: event.kind,
        runId: event.run_id,
        agent: event.agent,
        payload: event.payload,
      });
      if (!record) return;
      const agent = event.agent || UNKNOWN_AGENT;
      setRecordsByAgent((prev) => ({
        ...prev,
        [agent]: [...(prev[agent] ?? []), record],
      }));
    },
  });

  return useMemo(() => {
    const entriesByAgent: Record<string, ActivityEntry[]> = {};
    for (const [agent, records] of Object.entries(recordsByAgent)) {
      entriesByAgent[agent] = projectActivityFeed(records);
    }
    return { agents: Object.keys(entriesByAgent), entriesByAgent };
  }, [recordsByAgent]);
}
