/**
 * @implements ENT-012
 *
 * Pure derivation of {@link AgentSessionState} from a session's ordered
 * event stream (normalized from the journal and the per-role LLM call log,
 * see SRC-BUG-031, `agent-activity.ts`) plus the current time. The journal
 * and call logs are the source of truth: nothing here reads or writes
 * local UI state.
 */

import {
  AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS,
  AGENT_SESSION_STALE_THRESHOLD_MS,
  AgentSessionState,
} from "./agent-session-state";

/** Activity kinds that count as "the agent did something". */
export type AgentSessionActivityType =
  | "thought"
  | "action"
  | "response"
  | "elicitation"
  | "error";

export type AgentSessionEventType =
  | "started"
  | AgentSessionActivityType
  | "ended";

/**
 * One event in a single session's timeline, already filtered to that
 * session and ordered chronologically ascending (as read from the
 * journal/log, e.g. by `seq`).
 */
export interface AgentSessionEvent {
  agentId: string;
  sessionId: string;
  /** ISO-8601 timestamp, as stamped by the producer. */
  timestamp: string;
  type: AgentSessionEventType;
  /** Present only when `type` is `"ended"`; `0` means success. */
  exitCode?: number;
}

function toMs(value: string | number | Date): number {
  return value instanceof Date ? value.getTime() : new Date(value).getTime();
}

function addMs(timestamp: string, ms: number): string {
  return new Date(toMs(timestamp) + ms).toISOString();
}

function isActivity(
  event: AgentSessionEvent,
): event is AgentSessionEvent & { type: AgentSessionActivityType } {
  return (
    event.type === "thought" ||
    event.type === "action" ||
    event.type === "response" ||
    event.type === "elicitation" ||
    event.type === "error"
  );
}

function findLastActivity(
  events: readonly AgentSessionEvent[],
): (AgentSessionEvent & { type: AgentSessionActivityType }) | undefined {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    if (isActivity(event)) {
      return event;
    }
  }
  return undefined;
}

/**
 * Derives the current {@link AgentSessionState} of one session from its
 * event timeline. `events` must contain at least the session's `"started"`
 * event and must be ordered chronologically ascending; `now` is the wall
 * clock time to derive against.
 */
export function deriveAgentSessionState(
  events: readonly AgentSessionEvent[],
  now: Date | number,
): AgentSessionState {
  if (events.length === 0) {
    throw new Error("deriveAgentSessionState requires at least the session's \"started\" event");
  }

  const { agentId, sessionId } = events[0];
  const startedEvent = events.find((event) => event.type === "started") ?? events[0];
  const startedAt = startedEvent.timestamp;
  const nowMs = toMs(now);

  const lastEvent = events[events.length - 1];
  if (lastEvent.type === "ended") {
    const lastActivity = findLastActivity(events.slice(0, -1));
    return {
      agentId,
      sessionId,
      startedAt,
      state: lastEvent.exitCode === 0 ? "complete" : "error",
      lastActivityAt: lastActivity?.timestamp ?? lastEvent.timestamp,
      lastEventType: lastActivity?.type,
      notResponding: false,
    };
  }

  const lastActivity = findLastActivity(events);

  if (!lastActivity) {
    const elapsed = nowMs - toMs(startedAt);
    if (elapsed >= AGENT_SESSION_STALE_THRESHOLD_MS) {
      return {
        agentId,
        sessionId,
        startedAt,
        state: "stale",
        staleSince: addMs(startedAt, AGENT_SESSION_STALE_THRESHOLD_MS),
        notResponding: true,
      };
    }
    return {
      agentId,
      sessionId,
      startedAt,
      state: elapsed >= AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS ? "active" : "pending",
      notResponding: elapsed >= AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS,
    };
  }

  if (lastActivity.type === "error") {
    return {
      agentId,
      sessionId,
      startedAt,
      state: "error",
      lastActivityAt: lastActivity.timestamp,
      lastEventType: lastActivity.type,
      notResponding: false,
    };
  }

  const elapsedSinceActivity = nowMs - toMs(lastActivity.timestamp);

  if (elapsedSinceActivity >= AGENT_SESSION_STALE_THRESHOLD_MS) {
    return {
      agentId,
      sessionId,
      startedAt,
      state: "stale",
      lastActivityAt: lastActivity.timestamp,
      lastEventType: lastActivity.type,
      staleSince: addMs(lastActivity.timestamp, AGENT_SESSION_STALE_THRESHOLD_MS),
      notResponding: true,
    };
  }

  const notResponding = elapsedSinceActivity >= AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS;

  return {
    agentId,
    sessionId,
    startedAt,
    state: lastActivity.type === "elicitation" ? "awaitingInput" : "active",
    lastActivityAt: lastActivity.timestamp,
    lastEventType: lastActivity.type,
    notResponding,
  };
}
