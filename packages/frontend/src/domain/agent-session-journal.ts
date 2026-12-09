/**
 * @implements WID-015
 *
 * Journal/log record → {@link AgentSessionEvent} mapping: the one place
 * that says WHICH journal kinds count as a session starting, doing
 * something, waiting on a human, or ending. `domain/agent-activity.ts`
 * answers a different question (what one record looks like in the Log
 * tab's feed) and deliberately ignores `run/*`; this module answers "what
 * did this record do to the session's state" so
 * `deriveAgentSessionState` (ENT-012) can be fed straight off the live
 * journal stream.
 *
 * A record carrying no agent or no run id is dropped: `AgentSessionState`
 * is keyed by `(agentId, sessionId)`, and a run id IS the session id —
 * there is nothing to attribute a record without both to.
 */

import type { AgentSessionEvent, AgentSessionEventType } from "./derive-agent-session-state";

/** One journal event as the live SSE stream delivers it (`src/journal/models.py`). */
export interface AgentSessionJournalRecord {
  seq: number;
  ts: string;
  kind: string;
  agent?: string | null;
  run_id?: string | null;
  payload?: Record<string, unknown>;
}

/**
 * The journal kinds that move a session's state. Everything else (element
 * writes, gate decisions, delivery bookkeeping) says nothing about whether
 * the agent itself is alive, so it is ignored rather than counted as
 * activity — otherwise an idle agent would look busy because the engine
 * journalled something about its queue.
 */
const TYPE_BY_KIND: Readonly<Record<string, AgentSessionEventType>> = {
  "run/start": "started",
  "agent/start": "started",
  "run/end": "ended",
  "agent/end": "ended",
  "tool/call": "action",
  "tool/result": "action",
  "run/transcript": "response",
  "llm/call-finished": "response",
  // The agent stopped and put a question to the human — ENT-012's
  // `awaitingInput`, not silence.
  "escalation/human": "elicitation",
  "task/failed": "error",
};

/** `status`/`outcome` values that mean the run ended well. */
const SUCCESS_OUTCOMES = new Set(["ok", "success", "done", "completed", "passed"]);

/**
 * `exitCode` of an `"ended"` event: `0` unless the record's `outcome`/
 * `status` explicitly says otherwise. A `run/end` with no outcome at all
 * (an older writer, or a plain "the run is over" close) reads as success —
 * ENT-012 turns a non-zero code into the `error` state, and inventing a
 * failure out of a missing field would light every quiet run red.
 */
function exitCodeOf(payload: Record<string, unknown>): number {
  const outcome = payload.outcome ?? payload.status;
  if (typeof outcome !== "string") return 0;
  return SUCCESS_OUTCOMES.has(outcome.toLowerCase()) ? 0 : 1;
}

/**
 * Maps one journal record onto the session event it represents, or `null`
 * when the record says nothing about any session's state.
 */
export function toAgentSessionEvent(
  record: AgentSessionJournalRecord,
): AgentSessionEvent | null {
  const type = TYPE_BY_KIND[record.kind];
  if (!type) return null;
  const agentId = record.agent;
  const sessionId = record.run_id;
  if (!agentId || !sessionId) return null;

  const event: AgentSessionEvent = {
    agentId,
    sessionId,
    timestamp: record.ts,
    type,
  };
  if (type === "ended") {
    event.exitCode = exitCodeOf(record.payload ?? {});
  }
  return event;
}
