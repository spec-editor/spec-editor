// @vitest-environment jsdom
/**
 * @implements WID-037
 * @implements WID-038
 * @implements WID-041
 * @implements WID-087
 * @implements WID-117
 *
 * The core Agents timeline's journal → lanes builder: runs per agent session
 * with subagents as branches; run details (log, changes, cost, model). Only
 * runs with run/start are items; deployments and incidents yield none, and
 * there is no «No time» bucket.
 */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { buildAgentsTimeline, buildRunDetails, type AgentsJournalEvent } from "../agentsTimelineData";
import { TimelineRunDetails } from "../TimelineRunDetails";

const mcp = vi.hoisted(() => ({ callToolJson: vi.fn() }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp, useOptionalMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const T0 = Date.parse("2026-10-06T08:00:00.000Z");
const at = (min: number) => new Date(T0 + min * 60_000).toISOString();

const EVENTS: AgentsJournalEvent[] = [
  { ts: at(0), kind: "run/start", run_id: "r1", agent: "analyst", payload: { label: "Analyse SRC-1" } },
  { ts: at(1), kind: "llm/call-finished", run_id: "r1", agent: "analyst", payload: { model: "claude-sonnet-5-5", cost_usd: 0.25 } },
  { ts: at(2), kind: "run/start", run_id: "r1-sub", parent_run_id: "r1", agent: "explorer", payload: { label: "Search" } },
  { ts: at(4), kind: "run/end", run_id: "r1-sub", agent: "explorer", payload: { status: "ok" } },
  { ts: at(10), kind: "run/end", run_id: "r1", agent: "analyst", elements: ["MOD-1"], payload: { status: "ok" } },
  { ts: at(5), kind: "run/start", run_id: "r2", agent: "analyst", payload: { label: "Review" } },
  { ts: at(8), kind: "run/end", run_id: "r2", agent: "analyst", payload: { outcome: "stopped_stall" } },
  {
    ts: at(20),
    kind: "deployment/recorded",
    elements: ["DEP-1"],
    payload: { deployment_id: "DEP-1", environment: "ENV-test", version: "1.0.0", commit: "abc1234def" },
  },
  { ts: at(3), kind: "incident/updated", elements: ["SRC-BUG-1"], payload: { bug_id: "SRC-BUG-1", status: "analysis" } },
  { ts: at(30), kind: "incident/closed", elements: ["SRC-BUG-1"], payload: { bug_id: "SRC-BUG-1" } },
];

const ELEMENTS = [
  { id: "MOD-1", title: "Checkout", element_type: "module" },
  { id: "DEP-1", title: "Deployment 1", element_type: "deployment" },
  { id: "SRC-BUG-1", title: "Checkout timeout", element_type: "bug" },
  { id: "SRC-BUG-2", title: "Never journaled", element_type: "bug" },
  { id: "SRC-7", title: "Interview", element_type: "source" },
];

function build() {
  return buildAgentsTimeline({
    events: EVENTS,
    elements: ELEMENTS,
    windowStart: T0 - 60 * 60_000,
    now: T0 + 60 * 60_000,
  });
}

describe("agents timeline: buildAgentsTimeline", () => {
  it("puts runs on one lane per agent session, coloured by outcome, with subagents as branches", () => {
    const { agentRuns } = build();
    expect(agentRuns.map((r) => [r.id, r.session, r.outcome])).toEqual([
      ["r1", "analyst", "success"],
      ["r2", "analyst", "stopped_stall"],
    ]);
    expect(agentRuns[0].subagentCalls?.map((c) => c.id)).toEqual(["r1-sub"]);
  });

  it("yields no timeline item for deployment and incident events", () => {
    const data = build();
    expect(data.agentRuns.map((r) => r.id)).toEqual(["r1", "r2"]);
    expect(data.details.has("DEP-1")).toBe(false);
    expect(data.details.has("SRC-BUG-1")).toBe(false);
    expect(data).not.toHaveProperty("noTime");
  });

  it("gives a run details with who, duration, outcome, cost, model and Deliver targets", () => {
    const run = build().details.get("r1")!;
    expect(run).toMatchObject({
      kind: "run",
      who: "analyst",
      duration: "10m 0s",
      outcome: "success",
      cost: "$0.25",
      model: "claude-sonnet-5-5",
      relatedIds: ["MOD-1"],
      runId: "r1",
    });
  });

  it("drops a run without run/start — no item, no «No time» entry", () => {
    const data = buildAgentsTimeline({
      events: [{ ts: at(5), kind: "run/end", run_id: "old", agent: "coder", payload: { status: "failed" } }],
      windowStart: T0,
      now: T0 + 60 * 60_000,
    });
    expect(data.agentRuns).toEqual([]);
    expect(data.details.size).toBe(0);
    expect(data).not.toHaveProperty("noTime");
  });
});

describe("buildRunDetails", () => {
  it("collects a run's log, changed elements, cost and model", () => {
    const details = buildRunDetails([
      { ts: at(0), kind: "run/start", run_id: "r1", payload: { label: "Analyse" } },
      { ts: at(1), kind: "element/changed", run_id: "r1", elements: ["MOD-1"] },
      { ts: at(2), kind: "llm/call-finished", run_id: "r1", payload: { model: "claude-sonnet-5-5", cost_usd: 0.1 } },
      { ts: at(3), kind: "run/end", run_id: "r1", payload: { status: "ok" } },
    ]);
    expect(details.changes).toEqual(["MOD-1"]);
    expect(details.models).toEqual(["claude-sonnet-5-5"]);
    expect(details.cost).toBeCloseTo(0.1);
    expect(details.log).toHaveLength(4);
    expect(details.log[0]).toContain("run/start — Analyse");
  });
});

describe("TimelineRunDetails", () => {
  it("run details panel lists call models", async () => {
    mcp.callToolJson.mockImplementation(async (name: string) => name === "journal_query" ? {
      events: [
        { ts: at(0), kind: "run/start", run_id: "r1", payload: { label: "Analyse" } },
        { ts: at(1), kind: "llm/call-finished", run_id: "r1", payload: { model: "first-model" } },
        { ts: at(2), kind: "llm/call-finished", run_id: "r1", payload: { model: "second-model" } },
      ],
    } : {});
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      await act(async () => root.render(createElement(TimelineRunDetails, { runId: "r1" })));
      const section = container.querySelector('[data-section="model"]');
      expect(section?.textContent).toContain("first-model, second-model");
    } finally {
      act(() => root.unmount());
    }
  });
});
