/**
 * @implements WID-050
 *
 * Typed activity-entry model for the Agents inspector Log tab (SCR-014):
 * the journal and the per-role LLM call log (SRC-BUG-031's
 * logs/llm-runs/<role>/<run_id>.jsonl) are normalized into a single,
 * time-ordered feed of `ActivityEntry` records instead of raw text.
 *
 * Both sources may report the same logical step twice — once as an
 * ephemeral (streaming) record, once as its final version, correlated by
 * `eventId`. `projectActivityFeed` folds a record stream into a feed where
 * a later record with the same `eventId` replaces the earlier one in
 * place, and a tool-call result record attaches to the `action` entry it
 * belongs to instead of becoming its own feed entry.
 */

export interface ActivityEntryBase {
  /** Correlates streaming and final records of the same logical step. */
  eventId: string;
  /** ISO-8601 timestamp, as stamped by the producer. */
  timestamp: string;
  /** True while this is a streaming/partial record, false once final. */
  ephemeral: boolean;
}

export interface ActionResult {
  eventId: string;
  timestamp: string;
  ephemeral: boolean;
  output?: unknown;
  errorMessage?: string;
}

export interface ThoughtActivityEntry extends ActivityEntryBase {
  type: "thought";
  text: string;
}

export interface ActionActivityEntry extends ActivityEntryBase {
  type: "action";
  toolName: string;
  args?: Record<string, unknown>;
  /** Set once the matching tool-call result record has arrived. */
  result?: ActionResult;
}

export interface ElicitationActivityEntry extends ActivityEntryBase {
  type: "elicitation";
  prompt: string;
}

export interface ResponseActivityEntry extends ActivityEntryBase {
  type: "response";
  text: string;
}

export interface ErrorActivityEntry extends ActivityEntryBase {
  type: "error";
  message: string;
  stack?: string;
}

export type ActivityEntry =
  | ThoughtActivityEntry
  | ActionActivityEntry
  | ElicitationActivityEntry
  | ResponseActivityEntry
  | ErrorActivityEntry;

/**
 * A raw record after source-specific normalization, immediately before
 * folding into the feed. `action-result` is not itself a feed entry: it
 * carries the `eventId` of the `action` record it belongs to.
 */
export type AgentActivityRecord =
  | (Omit<ThoughtActivityEntry, "type"> & { type: "thought" })
  | (Omit<ActionActivityEntry, "type" | "result"> & { type: "action" })
  | (Omit<ElicitationActivityEntry, "type"> & { type: "elicitation" })
  | (Omit<ResponseActivityEntry, "type"> & { type: "response" })
  | (Omit<ErrorActivityEntry, "type"> & { type: "error" })
  | {
      type: "action-result";
      /** eventId of the `action` record this result belongs to. */
      actionEventId: string;
      timestamp: string;
      ephemeral: boolean;
      output?: unknown;
      errorMessage?: string;
    };

/** A journal record touching this agent's run, as read from the journal (see src/journal/models.py). */
export interface JournalEventRecord {
  seq: number;
  ts: string;
  kind: string;
  runId?: string | null;
  agent?: string | null;
  payload?: Record<string, unknown>;
}

/** One line of logs/llm-runs/<role>/<run_id>.jsonl (SRC-BUG-031). */
export interface LlmRunLogRecord {
  ts: string;
  role: string;
  agent?: string | null;
  runId: string;
  eventId: string;
  ephemeral?: boolean;
  type: "thought" | "action" | "elicitation" | "response" | "error";
  text?: string;
  toolName?: string;
  toolArgs?: Record<string, unknown>;
  message?: string;
  stack?: string;
}

/** Normalizes one LLM call-log line into a feed record, or `null` if it carries no displayable step. */
export function normalizeLlmRunLogRecord(
  record: LlmRunLogRecord,
): AgentActivityRecord | null {
  const base = {
    eventId: record.eventId,
    timestamp: record.ts,
    ephemeral: record.ephemeral ?? false,
  };
  switch (record.type) {
    case "thought":
      return { ...base, type: "thought", text: record.text ?? "" };
    case "action":
      return {
        ...base,
        type: "action",
        toolName: record.toolName ?? "",
        args: record.toolArgs,
      };
    case "elicitation":
      return { ...base, type: "elicitation", prompt: record.text ?? "" };
    case "response":
      return { ...base, type: "response", text: record.text ?? "" };
    case "error":
      return {
        ...base,
        type: "error",
        message: record.message ?? "",
        stack: record.stack,
      };
    default:
      return null;
  }
}

/** Normalizes one `tool/call` or `tool/result` journal event into a feed record, or `null` for other kinds. */
export function normalizeJournalEvent(
  event: JournalEventRecord,
): AgentActivityRecord | null {
  const payload = event.payload ?? {};
  const eventId = String(payload.call_id ?? payload.eventId ?? event.seq);
  const timestamp = event.ts;
  switch (event.kind) {
    case "tool/call":
      return {
        eventId,
        timestamp,
        ephemeral: false,
        type: "action",
        toolName: String(payload.tool_name ?? payload.toolName ?? ""),
        args: (payload.args as Record<string, unknown> | undefined) ?? undefined,
      };
    case "tool/result":
      return {
        type: "action-result",
        actionEventId: eventId,
        timestamp,
        ephemeral: false,
        output: payload.output ?? payload.result,
        errorMessage: payload.error_message as string | undefined,
      };
    default:
      return null;
  }
}

/**
 * Folds a time-ordered stream of normalized records into the typed
 * activity feed: a record whose `eventId` already appears in the feed
 * replaces that entry in place (ephemeral -> final, or final -> a later
 * final update), and `action-result` records attach to their action
 * instead of appending.
 */
export function projectActivityFeed(
  records: readonly AgentActivityRecord[],
): ActivityEntry[] {
  const feed: ActivityEntry[] = [];
  const indexByEventId = new Map<string, number>();

  for (const record of records) {
    if (record.type === "action-result") {
      const index = indexByEventId.get(record.actionEventId);
      const action = index === undefined ? undefined : feed[index];
      if (action === undefined || action.type !== "action") {
        continue;
      }
      action.result = {
        eventId: record.actionEventId,
        timestamp: record.timestamp,
        ephemeral: record.ephemeral,
        output: record.output,
        errorMessage: record.errorMessage,
      };
      continue;
    }

    const existingIndex = indexByEventId.get(record.eventId);
    if (existingIndex !== undefined) {
      const previous = feed[existingIndex];
      const next: ActivityEntry = { ...record } as ActivityEntry;
      if (next.type === "action" && previous.type === "action") {
        next.result = previous.result;
      }
      feed[existingIndex] = next;
      continue;
    }

    indexByEventId.set(record.eventId, feed.length);
    feed.push(record as ActivityEntry);
  }

  return feed;
}
