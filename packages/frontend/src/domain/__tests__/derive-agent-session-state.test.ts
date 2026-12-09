/**
 * @implements ENT-012 — the derivation rules of AgentSessionState: each of the
 * six state values on its own, and the transitions between them as one
 * session's event stream grows.
 */
import { describe, expect, it } from "vitest";

import {
  AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS,
  AGENT_SESSION_STALE_THRESHOLD_MS,
} from "../agent-session-state";
import { AgentSessionEvent, deriveAgentSessionState } from "../derive-agent-session-state";

const AGENT = "agent-1";
const SESSION = "session-1";
const T0 = "2026-09-25T00:00:00.000Z";

function started(timestamp: string): AgentSessionEvent {
  return { agentId: AGENT, sessionId: SESSION, timestamp, type: "started" };
}

function at(offsetMs: number): string {
  return new Date(new Date(T0).getTime() + offsetMs).toISOString();
}

function event(
  type: AgentSessionEvent["type"],
  offsetMs: number,
  exitCode?: number,
): AgentSessionEvent {
  return { agentId: AGENT, sessionId: SESSION, timestamp: at(offsetMs), type, exitCode };
}

describe("deriveAgentSessionState", () => {
  it("is pending right after start with no activity", () => {
    const state = deriveAgentSessionState([started(T0)], new Date(T0));
    expect(state.state).toBe("pending");
    expect(state.notResponding).toBe(false);
    expect(state.startedAt).toBe(T0);
  });

  it("flags notResponding and moves to active after 10s of silence since start", () => {
    const now = new Date(new Date(T0).getTime() + 10_000);
    const state = deriveAgentSessionState([started(T0)], now);
    expect(state.state).toBe("active");
    expect(state.notResponding).toBe(true);
  });

  it("is active on a recent thought/action/response", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "thought" },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T00:00:02.000Z"));
    expect(state.state).toBe("active");
    expect(state.lastEventType).toBe("thought");
    expect(state.notResponding).toBe(false);
  });

  it("is awaitingInput when the last event is an unanswered elicitation", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "elicitation" },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T00:00:02.000Z"));
    expect(state.state).toBe("awaitingInput");
  });

  it("returns to active once a response answers a prior elicitation", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "elicitation" },
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:02.000Z", type: "response" },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T00:00:03.000Z"));
    expect(state.state).toBe("active");
    expect(state.lastEventType).toBe("response");
  });

  it("is error on an explicit error event", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "error" },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T01:00:00.000Z"));
    expect(state.state).toBe("error");
  });

  it("is error when the session ends with a nonzero exit code", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "action" },
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:02.000Z", type: "ended", exitCode: 1 },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T00:00:03.000Z"));
    expect(state.state).toBe("error");
    expect(state.lastEventType).toBe("action");
  });

  it("is complete when the session ends successfully", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "response" },
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:02.000Z", type: "ended", exitCode: 0 },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-25T00:00:03.000Z"));
    expect(state.state).toBe("complete");
  });

  it("is stale after 30 minutes of inactivity since the last activity", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "thought" },
    ];
    const now = new Date(new Date("2026-09-25T00:00:01.000Z").getTime() + 30 * 60 * 1000);
    const state = deriveAgentSessionState(events, now);
    expect(state.state).toBe("stale");
    expect(state.staleSince).toBe(now.toISOString());
    expect(state.notResponding).toBe(true);
  });

  it("is stale after 30 minutes of inactivity since start with no activity at all", () => {
    const now = new Date(new Date(T0).getTime() + 30 * 60 * 1000);
    const state = deriveAgentSessionState([started(T0)], now);
    expect(state.state).toBe("stale");
  });

  it("stays complete even long after the session ended", () => {
    const events: AgentSessionEvent[] = [
      started(T0),
      { agentId: AGENT, sessionId: SESSION, timestamp: "2026-09-25T00:00:01.000Z", type: "ended", exitCode: 0 },
    ];
    const state = deriveAgentSessionState(events, new Date("2026-09-26T00:00:00.000Z"));
    expect(state.state).toBe("complete");
  });

  it("stays pending up to, but not at, the not-responding threshold", () => {
    const justBefore = deriveAgentSessionState(
      [started(T0)],
      new Date(at(AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS - 1)),
    );
    expect(justBefore.state).toBe("pending");
    expect(justBefore.notResponding).toBe(false);
  });

  it("stays active-but-not-responding up to, but not at, the stale threshold", () => {
    const events: AgentSessionEvent[] = [started(T0), event("thought", 1_000)];
    const justBefore = deriveAgentSessionState(
      events,
      new Date(at(1_000 + AGENT_SESSION_STALE_THRESHOLD_MS - 1)),
    );
    expect(justBefore.state).toBe("active");
    expect(justBefore.notResponding).toBe(true);
    expect(justBefore.staleSince).toBeUndefined();
  });
});

/**
 * The same session, derived again after each new record: what ENT-012 calls
 * "the state is recomputed on every new journal event". Each step
 * asserts the state the added record moves the session TO, so a broken
 * transition fails on its own line.
 */
describe("deriveAgentSessionState transitions", () => {
  function walk(steps: readonly [AgentSessionEvent, number, string][]) {
    const events: AgentSessionEvent[] = [];
    for (const [next, nowOffsetMs, expected] of steps) {
      events.push(next);
      const state = deriveAgentSessionState(events, new Date(at(nowOffsetMs)));
      expect(`${next.type}@${next.timestamp} -> ${state.state}`).toBe(
        `${next.type}@${next.timestamp} -> ${expected}`,
      );
    }
    return events;
  }

  it("walks pending -> active -> awaitingInput -> active -> complete", () => {
    walk([
      [started(T0), 0, "pending"],
      [event("thought", 1_000), 1_500, "active"],
      // An elicitation nobody has answered yet: the session waits for input.
      [event("elicitation", 2_000), 2_500, "awaitingInput"],
      // The answer arrives as a response record — back to working.
      [event("response", 3_000), 3_500, "active"],
      [event("ended", 4_000, 0), 4_500, "complete"],
    ]);
  });

  it("walks pending -> active -> error and stays error while time passes", () => {
    const events = walk([
      [started(T0), 0, "pending"],
      [event("action", 1_000), 1_500, "active"],
      [event("error", 2_000), 2_500, "error"],
    ]);
    // `error` is terminal against the clock: no 10s/30min timer moves it.
    const later = deriveAgentSessionState(events, new Date(at(AGENT_SESSION_STALE_THRESHOLD_MS)));
    expect(later.state).toBe("error");
    expect(later.notResponding).toBe(false);
  });

  it("walks awaitingInput -> stale when the answer never comes", () => {
    const events = [started(T0), event("elicitation", 1_000)];
    expect(deriveAgentSessionState(events, new Date(at(2_000))).state).toBe("awaitingInput");
    const stale = deriveAgentSessionState(
      events,
      new Date(at(1_000 + AGENT_SESSION_STALE_THRESHOLD_MS)),
    );
    expect(stale.state).toBe("stale");
    expect(stale.staleSince).toBe(at(1_000 + AGENT_SESSION_STALE_THRESHOLD_MS));
  });

  it("walks active -> stale -> active again once a late record arrives", () => {
    const events = [started(T0), event("action", 1_000)];
    const stale = deriveAgentSessionState(
      events,
      new Date(at(1_000 + AGENT_SESSION_STALE_THRESHOLD_MS)),
    );
    expect(stale.state).toBe("stale");

    // The journal is the source of truth: a record after the stale threshold
    // revives the session rather than leaving it stuck.
    events.push(event("response", 1_000 + AGENT_SESSION_STALE_THRESHOLD_MS + 5_000));
    const revived = deriveAgentSessionState(
      events,
      new Date(at(1_000 + AGENT_SESSION_STALE_THRESHOLD_MS + 5_000)),
    );
    expect(revived.state).toBe("active");
    expect(revived.notResponding).toBe(false);
    expect(revived.staleSince).toBeUndefined();
  });

  it("walks awaitingInput -> error on a nonzero exit code, keeping the last activity", () => {
    const events = walk([
      [started(T0), 0, "pending"],
      [event("elicitation", 1_000), 1_500, "awaitingInput"],
      // Nobody answered and the run died: a nonzero exit is an error, not a
      // completion, whatever the last activity record was.
      [event("ended", 2_000, 2), 2_500, "error"],
    ]);
    const state = deriveAgentSessionState(events, new Date(at(2_500)));
    expect(state.lastEventType).toBe("elicitation");
    expect(state.lastActivityAt).toBe(at(1_000));
  });
});
