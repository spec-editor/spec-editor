/** @implements WID-076 */
import { describe, expect, it } from "vitest";
import { deriveAgentInspectorStatus } from "../agent-inspector-status";
import type { AgentSessionState } from "../agent-session-state";

const base: AgentSessionState = {
  agentId: "coder",
  sessionId: "s1",
  startedAt: "2026-09-25T00:00:00.000Z",
  state: "stale",
  notResponding: true,
};

describe("deriveAgentInspectorStatus", () => {
  it("never reports stale while work is unfinished", () => {
    const s = deriveAgentInspectorStatus({ ...base, busyCount: 1 });
    expect(s.state).toBe("active");
    expect(s.notResponding).toBe(true);
  });
  it("marks unknown values as no data with a reason", () => {
    const s = deriveAgentInspectorStatus(base);
    expect(s.state).toBe("stale");
    for (const f of [s.activeModel, s.busyCount, s.limit]) {
      expect(f.known).toBe(false);
      if (!f.known) expect(f.reason).not.toBe("");
    }
  });
  it("treats a zero max limit as unknown, not as 0", () => {
    expect(deriveAgentInspectorStatus({ ...base, limit: { used: 0, max: 0 } }).limit.known).toBe(false);
  });
  it("passes known values through", () => {
    const s = deriveAgentInspectorStatus({ ...base, activeModel: "opus", busyCount: 0, limit: { used: 3, max: 10 } });
    expect(s.activeModel).toEqual({ known: true, value: "opus" });
    expect(s.busyCount).toEqual({ known: true, value: 0 });
  });
});
