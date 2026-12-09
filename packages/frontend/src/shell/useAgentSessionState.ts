"use client";

/**
 * @implements ENT-012
 *
 * React binding for `AgentSessionStateStore` (`domain/agent-session-state-store.ts`):
 * subscribes a component to one session's recomputes — event-driven
 * (`ingest`) or timer-driven (`notResponding`/`stale` thresholds) — so a
 * mounted indicator (WID-049) stays current without a page reload.
 */
import { useCallback, useSyncExternalStore } from "react";
import type { AgentSessionState } from "@/domain/agent-session-state";
import type { AgentSessionStateStore } from "@/domain/agent-session-state-store";

export function useAgentSessionState(
  store: AgentSessionStateStore,
  agentId: string,
  sessionId: string,
): AgentSessionState | undefined {
  const subscribe = useCallback(
    (onStoreChange: () => void) => store.subscribe(agentId, sessionId, onStoreChange),
    [store, agentId, sessionId],
  );
  const getSnapshot = useCallback(
    () => store.getState(agentId, sessionId),
    [store, agentId, sessionId],
  );
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
