/**
 * @implements ENT-012 — the two time-driven transitions of AgentSessionState
 * (10 s → `notResponding`, 30 min → `stale`) under fake timers: they have to
 * fire from the clock alone, with no further journal record.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS,
  AGENT_SESSION_STALE_THRESHOLD_MS,
} from "../agent-session-state";
import { AgentSessionStateStore } from "../agent-session-state-store";
import { AgentSessionEvent } from "../derive-agent-session-state";

const AGENT = "agent-1";
const SESSION = "session-1";
const T0 = "2026-09-25T00:00:00.000Z";

function started(timestamp: string): AgentSessionEvent {
  return { agentId: AGENT, sessionId: SESSION, timestamp, type: "started" };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(T0));
});

afterEach(() => {
  vi.useRealTimers();
});

describe("AgentSessionStateStore", () => {
  it("recomputes immediately on ingest", () => {
    const store = new AgentSessionStateStore();
    const state = store.ingest(started(T0));
    expect(state.state).toBe("pending");
    expect(store.getState(AGENT, SESSION)?.state).toBe("pending");
  });

  it("flags notResponding on a timer 10s after start with no further activity", () => {
    const store = new AgentSessionStateStore();
    const listener = vi.fn();
    store.ingest(started(T0));
    store.subscribe(AGENT, SESSION, listener);

    vi.advanceTimersByTime(10_000);

    const state = store.getState(AGENT, SESSION);
    expect(state?.state).toBe("active");
    expect(state?.notResponding).toBe(true);
    expect(listener).toHaveBeenCalledWith(expect.objectContaining({ state: "active", notResponding: true }));
  });

  it("moves to stale on a timer 30 minutes after the last activity, with staleSince filled", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));

    vi.advanceTimersByTime(30 * 60 * 1000);

    const state = store.getState(AGENT, SESSION);
    expect(state?.state).toBe("stale");
    expect(state?.staleSince).toBeDefined();
  });

  it("a new event resets the notResponding/stale timers", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));

    vi.advanceTimersByTime(9_000);
    store.ingest({
      agentId: AGENT,
      sessionId: SESSION,
      timestamp: new Date().toISOString(),
      type: "thought",
    });
    expect(store.getState(AGENT, SESSION)?.notResponding).toBe(false);

    vi.advanceTimersByTime(9_999);
    expect(store.getState(AGENT, SESSION)?.notResponding).toBe(false);

    vi.advanceTimersByTime(1);
    expect(store.getState(AGENT, SESSION)?.notResponding).toBe(true);
  });

  it("stops scheduling timers once a session reaches a terminal state", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));
    store.ingest({
      agentId: AGENT,
      sessionId: SESSION,
      timestamp: new Date().toISOString(),
      type: "ended",
      exitCode: 0,
    });

    expect(vi.getTimerCount()).toBe(0);
    vi.advanceTimersByTime(60 * 60 * 1000);
    expect(store.getState(AGENT, SESSION)?.state).toBe("complete");
  });

  it("clears the pending timer on closeSession, leaving no timers behind", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));
    expect(vi.getTimerCount()).toBe(1);

    store.closeSession(AGENT, SESSION);

    expect(vi.getTimerCount()).toBe(0);
    expect(store.getState(AGENT, SESSION)).toBeUndefined();
  });

  it("holds pending until the 10s threshold is actually reached", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));

    vi.advanceTimersByTime(AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS - 1);
    expect(store.getState(AGENT, SESSION)?.state).toBe("pending");
    expect(store.getState(AGENT, SESSION)?.notResponding).toBe(false);

    vi.advanceTimersByTime(1);
    expect(store.getState(AGENT, SESSION)?.notResponding).toBe(true);
  });

  it("crosses both thresholds in turn from the clock alone after an activity record", () => {
    const store = new AgentSessionStateStore();
    const listener = vi.fn();
    store.ingest(started(T0));
    store.subscribe(AGENT, SESSION, listener);
    const activityAt = new Date(new Date(T0).getTime() + 1_000);
    vi.advanceTimersByTime(1_000);
    store.ingest({
      agentId: AGENT,
      sessionId: SESSION,
      timestamp: activityAt.toISOString(),
      type: "thought",
    });
    expect(store.getState(AGENT, SESSION)?.state).toBe("active");
    listener.mockClear();

    // 10 s of silence: still `active`, now flagged — one timer-driven notify.
    vi.advanceTimersByTime(AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS);
    expect(store.getState(AGENT, SESSION)).toMatchObject({ state: "active", notResponding: true });
    expect(listener).toHaveBeenCalledTimes(1);

    // Just short of 30 min since that record: not stale yet.
    vi.advanceTimersByTime(
      AGENT_SESSION_STALE_THRESHOLD_MS - AGENT_SESSION_NOT_RESPONDING_THRESHOLD_MS - 1,
    );
    expect(store.getState(AGENT, SESSION)?.state).toBe("active");

    vi.advanceTimersByTime(1);
    const stale = store.getState(AGENT, SESSION);
    expect(stale?.state).toBe("stale");
    // `staleSince` is anchored to the last activity, not to "now".
    expect(stale?.staleSince).toBe(
      new Date(activityAt.getTime() + AGENT_SESSION_STALE_THRESHOLD_MS).toISOString(),
    );
    expect(listener).toHaveBeenCalledTimes(2);

    // `stale` cannot change with time alone: no timer is left running.
    expect(vi.getTimerCount()).toBe(0);
  });

  it("clears every session's pending timer on dispose", () => {
    const store = new AgentSessionStateStore();
    store.ingest(started(T0));
    store.ingest({ agentId: "agent-2", sessionId: "session-2", timestamp: T0, type: "started" });
    expect(vi.getTimerCount()).toBe(2);

    store.dispose();

    expect(vi.getTimerCount()).toBe(0);
  });
});
