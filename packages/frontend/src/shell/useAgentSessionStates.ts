"use client";

/**
 * @implements WID-015
 * @implements WID-049
 *
 * The live session state the sidebar's Agents tree renders next to each
 * agent's health light (`useAgentSessionStates`, keyed per AGENT) and the
 * one the delivery board's cards render (`useElementSessionStates`, the
 * same states keyed per ELEMENT). `shell/useAgentSessionState.ts` binds ONE
 * known `(agentId, sessionId)` pair for an already-open inspector; these
 * hooks are the other direction — they don't know which sessions exist,
 * they discover them from the journal stream and keep the newest session
 * per key, which is what a tree row or a board card can show.
 *
 * Every new journal record arriving over SSE (`mcp/useSseEvents.ts`) is
 * mapped by `domain/agent-session-journal.ts` and `ingest`ed into one
 * shared `AgentSessionStateStore`, so the derived state — including
 * `lastActivityAt` and the `notResponding` flag — is recomputed and
 * pushed to the surface with no manual refresh. The store also recomputes
 * on its own timers (the `notResponding`/`stale` thresholds are pure
 * functions of wall-clock time), and those recomputes reach the surface
 * through the very same subscription, so an agent that simply goes quiet
 * still changes colour.
 *
 * The two keyings differ ONLY in which keys a record claims for its
 * session, never in the state itself: WID-049's indicator has to read the
 * same on a board card as in the tree and the inspector, so all three take
 * their `AgentSessionState` from this one store rather than from a local
 * per-view UI state of their own.
 */
import { useEffect, useRef, useState } from "react";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import type { AgentSessionState } from "@/domain/agent-session-state";
import { AgentSessionStateStore } from "@/domain/agent-session-state-store";
import { toAgentSessionEvent } from "@/domain/agent-session-journal";

/** The newest session state per key — an agent key as `registry_get` names agents, or an element id. */
export type AgentSessionStates = Readonly<Record<string, AgentSessionState>>;

/**
 * Whether `next` should replace `previous` as the key's displayed session.
 * A recompute of the session already on screen always wins; a DIFFERENT
 * session only wins if it started no earlier — a timer-driven recompute of
 * an abandoned older run must not overwrite the run the agent (or the
 * element's card) is actually in now.
 */
function supersedes(previous: AgentSessionState | undefined, next: AgentSessionState): boolean {
  if (!previous) return true;
  if (previous.sessionId === next.sessionId) return true;
  return Date.parse(next.startedAt) >= Date.parse(previous.startedAt);
}

/** Which display keys a journal record claims for its session. */
type KeysFor = (record: JournalSseEvent) => readonly string[];

/** One key: the agent itself — the tree shows a row per agent. */
const agentKeys: KeysFor = (record) => (record.agent ? [record.agent] : []);

/**
 * Every element the record is about — the board shows a card per element,
 * so a card's session is whichever session's journal records name it.
 * Read off ANY record of the session, not only the ones that move its
 * state: the kinds that say the agent is alive (`run/*`, `tool/*`,
 * `run/transcript`, …) mostly carry no element ids at all, while the ones
 * that do (`element/changed`, `delegation/start`, `gate/decision`, …) say
 * nothing about liveness. Attribution and activity are different
 * questions, and each is answered by the records that can answer it.
 */
const elementKeys: KeysFor = (record) => record.elements ?? [];

function sessionKeyOf(agentId: string, sessionId: string): string {
  return `${agentId} ${sessionId}`;
}

/**
 * The shared body of both hooks: one store fed by the journal stream, with
 * the derived state published under whichever keys `keysFor` extracts.
 */
function useSessionStatesKeyedBy(keysFor: KeysFor): AgentSessionStates {
  const storeRef = useRef<AgentSessionStateStore | null>(null);
  if (storeRef.current === null) {
    storeRef.current = new AgentSessionStateStore();
  }
  const store = storeRef.current;

  const [byKey, setByKey] = useState<Record<string, AgentSessionState>>({});
  // `(agentId, sessionId)` pairs already wired to `setByKey` — the store
  // notifies per session, so each newly discovered one is subscribed once.
  const subscribed = useRef(new Set<string>());
  // Display keys claimed so far by each subscribed session: one session's
  // recompute has to reach every key it is shown under (an agent shows up
  // once, but a session touches many elements over its life).
  const keysBySession = useRef(new Map<string, Set<string>>());

  useEffect(() => {
    const subscriptions = subscribed.current;
    const claimedKeys = keysBySession.current;
    return () => {
      store.dispose();
      subscriptions.clear();
      claimedKeys.clear();
    };
  }, [store]);

  const publish = (state: AgentSessionState) => {
    const keys = keysBySession.current.get(sessionKeyOf(state.agentId, state.sessionId));
    if (!keys || keys.size === 0) return;
    setByKey((prev) => {
      let next = prev;
      for (const key of keys) {
        if (!supersedes(prev[key], state)) continue;
        if (next === prev) next = { ...prev };
        next[key] = state;
      }
      return next;
    });
  };

  useSseEvents({
    onJournalEvent: (data: JournalSseEvent) => {
      const event = toAgentSessionEvent(data);
      // A record of a session we've never seen start or act tells us
      // nothing to show: the store has no derived state for it, and a card
      // or row is better off bare than carrying a made-up "pending".
      if (event && !subscribed.current.has(sessionKeyOf(event.agentId, event.sessionId))) {
        subscribed.current.add(sessionKeyOf(event.agentId, event.sessionId));
        store.subscribe(event.agentId, event.sessionId, publish);
      }

      const agentId = data.agent;
      const sessionId = data.run_id;
      if (agentId && sessionId && subscribed.current.has(sessionKeyOf(agentId, sessionId))) {
        const key = sessionKeyOf(agentId, sessionId);
        let claimed = keysBySession.current.get(key);
        if (!claimed) {
          claimed = new Set();
          keysBySession.current.set(key, claimed);
        }
        let added = false;
        for (const displayKey of keysFor(data)) {
          if (!claimed.has(displayKey)) {
            claimed.add(displayKey);
            added = true;
          }
        }
        // A key claimed by a session that is already deriving a state (an
        // element first named halfway through a run) gets it right away,
        // without waiting for the next event or timer.
        if (added && !event) {
          const state = store.getState(agentId, sessionId);
          if (state) publish(state);
        }
      }

      if (event) store.ingest(event);
    },
  });

  return byKey;
}

/** WID-015: the newest session state per agent, for the Agents tree's rows. */
export function useAgentSessionStates(): AgentSessionStates {
  return useSessionStatesKeyedBy(agentKeys);
}

/**
 * WID-049: the newest session state per element id, for the delivery
 * board's cards — the same store, the same derivation, the same indicator.
 */
export function useElementSessionStates(): AgentSessionStates {
  return useSessionStatesKeyedBy(elementKeys);
}
