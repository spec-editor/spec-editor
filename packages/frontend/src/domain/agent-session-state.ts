/**
 * @implements ENT-012
 *
 * AgentSessionState — the computed state of one agent session, shared across
 * every UI view (org graph health light, board cards, Agents inspector). The
 * journal and call logs are the source of truth; this module only defines
 * the shape, not the derivation itself (derivation lives with the
 * journal/log readers that produce it).
 *
 * `notResponding` is a flag on top of `state`, not a separate state value:
 * per ENT-012, a session that has had no activity for
 * `AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS` since it started stays
 * `active` but with `notResponding: true`; at
 * `AGENT_SESSION_STALE_THRESHOLD_MS` of inactivity it becomes `stale`.
 */

export type AgentSessionStateValue =
  | "pending"
  | "active"
  | "awaitingInput"
  | "error"
  | "complete"
  | "stale";

/** No activity since start for this long: session is flagged `notResponding`. */
export const AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS = 10_000;

/** No activity for this long: session state becomes `stale`. */
export const AGENT_SESSION_STALE_THRESHOLD_MS = 30 * 60 * 1000;

/** One step of the escalation ladder (COM-061): model, effort and attempt number. */
export interface LadderStep {
  model: string;
  effort: string;
  attempt: number;
}

export interface FailedLadderStep extends LadderStep {
  reason: string;
}

export interface AgentSessionState {
  agentId: string;
  sessionId: string;
  state: AgentSessionStateValue;
  /** ISO timestamp of the most recent journal/log record, if any. */
  lastActivityAt?: string;
  /** e.g. "thought" | "action" | "response" | "elicitation" | "error". */
  lastEventType?: string;
  startedAt: string;
  /** ISO timestamp the session first crossed the stale threshold. */
  staleSince?: string;
  notResponding: boolean;
  /** Model the session is running on, when a journal/log record named it. */
  activeModel?: string;
  /** Tasks the agent has taken and not finished; > 0 means unfinished work. */
  busyCount?: number;
  /** Request limit of the agent's provider window; absent when unknown. */
  limit?: { used: number; max: number };
  /** Ladder step that solved the task (COM-062); absent while unsolved. */
  solvedStep?: LadderStep;
  /** Earlier ladder steps that failed, with the reason each one failed. */
  failedSteps?: FailedLadderStep[];
}
