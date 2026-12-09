/**
 * WID-015: which journal records move an agent session's state, and what
 * they map to. The derivation itself is ENT-012's and is covered by
 * `derive-agent-session-state.test.ts`; this pins down only the mapping.
 */
import { describe, expect, it } from "vitest";
import { toAgentSessionEvent } from "../agent-session-journal";
import { deriveAgentSessionState } from "../derive-agent-session-state";

function record(kind: string, payload?: Record<string, unknown>) {
  return {
    seq: 1,
    ts: "2026-09-26T10:00:00.000Z",
    kind,
    agent: "coder",
    run_id: "run-1",
    payload,
  };
}

describe("toAgentSessionEvent", () => {
  it("maps the session-lifecycle kinds", () => {
    expect(toAgentSessionEvent(record("run/start"))?.type).toBe("started");
    expect(toAgentSessionEvent(record("agent/start"))?.type).toBe("started");
    expect(toAgentSessionEvent(record("run/end"))?.type).toBe("ended");
    expect(toAgentSessionEvent(record("agent/end"))?.type).toBe("ended");
  });

  it("maps the activity kinds ENT-012 derives from", () => {
    expect(toAgentSessionEvent(record("tool/call"))?.type).toBe("action");
    expect(toAgentSessionEvent(record("tool/result"))?.type).toBe("action");
    expect(toAgentSessionEvent(record("run/transcript"))?.type).toBe("response");
    expect(toAgentSessionEvent(record("llm/call-finished"))?.type).toBe("response");
    expect(toAgentSessionEvent(record("escalation/human"))?.type).toBe("elicitation");
    expect(toAgentSessionEvent(record("task/failed"))?.type).toBe("error");
  });

  it("carries the agent, the run as the session id, and the timestamp", () => {
    expect(toAgentSessionEvent(record("tool/call"))).toEqual({
      agentId: "coder",
      sessionId: "run-1",
      timestamp: "2026-09-26T10:00:00.000Z",
      type: "action",
    });
  });

  it("ignores records that say nothing about a session's state", () => {
    expect(toAgentSessionEvent(record("element/changed", { action: "updated" }))).toBeNull();
    expect(toAgentSessionEvent(record("gate/decision"))).toBeNull();
    expect(toAgentSessionEvent(record("agent/heartbeat"))).toBeNull();
  });

  it("drops a record with no agent or no run id — there is nothing to attribute it to", () => {
    expect(toAgentSessionEvent({ ...record("tool/call"), agent: null })).toBeNull();
    expect(toAgentSessionEvent({ ...record("tool/call"), run_id: null })).toBeNull();
  });

  it("reads the outcome of an end into an exit code, defaulting to success", () => {
    expect(toAgentSessionEvent(record("run/end", { outcome: "success" }))?.exitCode).toBe(0);
    expect(toAgentSessionEvent(record("run/end", { status: "ok" }))?.exitCode).toBe(0);
    expect(toAgentSessionEvent(record("run/end", { status: "cancelled" }))?.exitCode).toBe(1);
    expect(toAgentSessionEvent(record("run/end", { outcome: "failed" }))?.exitCode).toBe(1);
    expect(toAgentSessionEvent(record("run/end"))?.exitCode).toBe(0);
  });

  it("feeds deriveAgentSessionState straight off the mapped stream", () => {
    const events = [
      toAgentSessionEvent(record("run/start"))!,
      toAgentSessionEvent({ ...record("escalation/human"), ts: "2026-09-26T10:00:05.000Z" })!,
    ];
    const state = deriveAgentSessionState(events, Date.parse("2026-09-26T10:00:06.000Z"));
    expect(state).toMatchObject({
      agentId: "coder",
      sessionId: "run-1",
      state: "awaitingInput",
      lastActivityAt: "2026-09-26T10:00:05.000Z",
      notResponding: false,
    });
  });
});
