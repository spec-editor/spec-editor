import { describe, expect, it } from "vitest";

import {
  ActionActivityEntry,
  AgentActivityRecord,
  normalizeJournalEvent,
  normalizeLlmRunLogRecord,
  projectActivityFeed,
} from "../agent-activity";

describe("projectActivityFeed", () => {
  it("keeps the feed in the order records arrive", () => {
    const feed = projectActivityFeed([
      { eventId: "e1", timestamp: "t1", ephemeral: false, type: "thought", text: "thinking" },
      { eventId: "e2", timestamp: "t2", ephemeral: false, type: "response", text: "done" },
    ]);
    expect(feed.map((entry) => entry.type)).toEqual(["thought", "response"]);
  });

  it("produces all five entry types, each in its arrival-time position", () => {
    const records: AgentActivityRecord[] = [
      { eventId: "e1", timestamp: "t1", ephemeral: false, type: "thought", text: "thinking" },
      { eventId: "e2", timestamp: "t2", ephemeral: false, type: "action", toolName: "search" },
      { eventId: "e3", timestamp: "t3", ephemeral: false, type: "elicitation", prompt: "which one?" },
      { eventId: "e4", timestamp: "t4", ephemeral: false, type: "response", text: "done" },
      { eventId: "e5", timestamp: "t5", ephemeral: false, type: "error", message: "boom" },
    ];

    const feed = projectActivityFeed(records);

    expect(feed.map((entry) => entry.type)).toEqual([
      "thought",
      "action",
      "elicitation",
      "response",
      "error",
    ]);
    expect(feed.map((entry) => entry.timestamp)).toEqual(["t1", "t2", "t3", "t4", "t5"]);
  });

  it("replaces an ephemeral entry in place when the final record shares its eventId", () => {
    const records: AgentActivityRecord[] = [
      { eventId: "e1", timestamp: "t1", ephemeral: false, type: "thought", text: "before" },
      { eventId: "stream-1", timestamp: "t2", ephemeral: true, type: "response", text: "partial" },
      { eventId: "e3", timestamp: "t3", ephemeral: false, type: "thought", text: "after" },
      { eventId: "stream-1", timestamp: "t4", ephemeral: false, type: "response", text: "final" },
    ];

    const feed = projectActivityFeed(records);

    expect(feed).toHaveLength(3);
    expect(feed.map((entry) => entry.eventId)).toEqual(["e1", "stream-1", "e3"]);
    const response = feed[1];
    expect(response.type).toBe("response");
    expect(response.ephemeral).toBe(false);
    if (response.type === "response") {
      expect(response.text).toBe("final");
    }
  });

  it("attaches a tool-call result to its originating action entry instead of appending", () => {
    const records: AgentActivityRecord[] = [
      { eventId: "call-1", timestamp: "t1", ephemeral: false, type: "action", toolName: "search" },
      {
        type: "action-result",
        actionEventId: "call-1",
        timestamp: "t2",
        ephemeral: false,
        output: { hits: 3 },
      },
    ];

    const feed = projectActivityFeed(records);

    expect(feed).toHaveLength(1);
    const action = feed[0] as ActionActivityEntry;
    expect(action.type).toBe("action");
    expect(action.result?.output).toEqual({ hits: 3 });
  });

  it("keeps an action's result across a later update of the same action eventId", () => {
    const records: AgentActivityRecord[] = [
      { eventId: "call-1", timestamp: "t1", ephemeral: true, type: "action", toolName: "search" },
      {
        type: "action-result",
        actionEventId: "call-1",
        timestamp: "t2",
        ephemeral: false,
        output: "ok",
      },
      { eventId: "call-1", timestamp: "t3", ephemeral: false, type: "action", toolName: "search", args: { q: "x" } },
    ];

    const feed = projectActivityFeed(records);

    expect(feed).toHaveLength(1);
    const action = feed[0] as ActionActivityEntry;
    expect(action.ephemeral).toBe(false);
    expect(action.args).toEqual({ q: "x" });
    expect(action.result?.output).toBe("ok");
  });

  it("drops an action-result whose action has not been seen", () => {
    const feed = projectActivityFeed([
      { type: "action-result", actionEventId: "missing", timestamp: "t1", ephemeral: false, output: "x" },
    ]);
    expect(feed).toHaveLength(0);
  });
});

describe("normalizeLlmRunLogRecord", () => {
  it("normalizes a thought entry from the SRC-BUG-031 call log", () => {
    const record = normalizeLlmRunLogRecord({
      ts: "t1",
      role: "coder",
      runId: "run-1",
      eventId: "e1",
      type: "thought",
      text: "thinking",
    });
    expect(record).toEqual({
      eventId: "e1",
      timestamp: "t1",
      ephemeral: false,
      type: "thought",
      text: "thinking",
    });
  });

  it("normalizes an action entry from the SRC-BUG-031 call log", () => {
    const record = normalizeLlmRunLogRecord({
      ts: "t1",
      role: "coder",
      runId: "run-1",
      eventId: "e1",
      type: "action",
      toolName: "search",
      toolArgs: { q: "x" },
    });
    expect(record).toEqual({
      eventId: "e1",
      timestamp: "t1",
      ephemeral: false,
      type: "action",
      toolName: "search",
      args: { q: "x" },
    });
  });

  it("normalizes an elicitation entry from the SRC-BUG-031 call log", () => {
    const record = normalizeLlmRunLogRecord({
      ts: "t1",
      role: "coder",
      runId: "run-1",
      eventId: "e1",
      type: "elicitation",
      text: "which one?",
    });
    expect(record).toEqual({
      eventId: "e1",
      timestamp: "t1",
      ephemeral: false,
      type: "elicitation",
      prompt: "which one?",
    });
  });

  it("normalizes a response entry from the SRC-BUG-031 call log", () => {
    const record = normalizeLlmRunLogRecord({
      ts: "t1",
      role: "coder",
      runId: "run-1",
      eventId: "e1",
      type: "response",
      text: "done",
    });
    expect(record).toEqual({
      eventId: "e1",
      timestamp: "t1",
      ephemeral: false,
      type: "response",
      text: "done",
    });
  });

  it("normalizes an error entry from the SRC-BUG-031 call log", () => {
    const record = normalizeLlmRunLogRecord({
      ts: "t1",
      role: "coder",
      runId: "run-1",
      eventId: "e1",
      type: "error",
      message: "boom",
      stack: "trace",
    });
    expect(record).toEqual({
      eventId: "e1",
      timestamp: "t1",
      ephemeral: false,
      type: "error",
      message: "boom",
      stack: "trace",
    });
  });
});

describe("normalizeJournalEvent", () => {
  it("normalizes a tool/call event into an action record", () => {
    const record = normalizeJournalEvent({
      seq: 42,
      ts: "t1",
      kind: "tool/call",
      payload: { call_id: "call-1", tool_name: "search", args: { q: "x" } },
    });
    expect(record).toEqual({
      eventId: "call-1",
      timestamp: "t1",
      ephemeral: false,
      type: "action",
      toolName: "search",
      args: { q: "x" },
    });
  });

  it("normalizes a tool/result event into an action-result record", () => {
    const record = normalizeJournalEvent({
      seq: 43,
      ts: "t2",
      kind: "tool/result",
      payload: { call_id: "call-1", result: { hits: 1 } },
    });
    expect(record).toEqual({
      type: "action-result",
      actionEventId: "call-1",
      timestamp: "t2",
      ephemeral: false,
      output: { hits: 1 },
      errorMessage: undefined,
    });
  });

  it("returns null for journal kinds outside this projection", () => {
    expect(normalizeJournalEvent({ seq: 1, ts: "t1", kind: "run/start" })).toBeNull();
  });
});
