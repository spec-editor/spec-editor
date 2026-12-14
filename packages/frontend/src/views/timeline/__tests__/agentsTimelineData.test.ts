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
import {
  RUN_KINDS,
  buildAgentsTimeline,
  buildRunDetails,
  type AgentsJournalEvent,
} from "../agentsTimelineData";
import { renderDetailFields } from "../timelineDetails";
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

  // @implements WID-037
  it("aborted and task-done runs end at their terminal event", () => {
    expect(RUN_KINDS).toEqual(
      expect.arrayContaining(["run/start", "run/end", "run/aborted", "task/done", "task/failed"]),
    );
    const now = T0 + 60 * 60_000;
    const data = buildAgentsTimeline({
      events: [
        {
          ts: at(0),
          kind: "run/start",
          run_id: "PLAN-COM-2782::deploy-test",
          agent: "devops",
          payload: {
            label: "devops:PLAN-COM-2782::deploy-test",
            task_id: "PLAN-COM-2782::deploy-test",
            loop_pid: 71001,
          },
        },
        {
          ts: at(15),
          kind: "run/aborted",
          run_id: "PLAN-COM-2782::deploy-test",
          agent: "devops",
          payload: {
            task_id: "PLAN-COM-2782::deploy-test",
            reason: "loop_down",
            outcome: "failed",
            loop_pid: 71001,
          },
        },
        {
          ts: at(5),
          kind: "run/start",
          run_id: "PLAN-COM-874::T1",
          agent: "coding",
          payload: {
            label: "coding:PLAN-COM-874::T1",
            task_id: "PLAN-COM-874::T1",
            loop_pid: 81604,
          },
        },
        {
          ts: at(22),
          kind: "task/done",
          elements: ["COM-874"],
          payload: {
            task_id: "PLAN-COM-874::T1",
            role: "coding",
            status: "ok",
          },
        },
        {
          ts: at(10),
          kind: "run/start",
          run_id: "r-task-failed",
          agent: "coding",
          payload: {
            label: "coding:PLAN-COM-874::T2",
            task_id: "PLAN-COM-874::T2",
          },
        },
        {
          ts: at(18),
          kind: "task/failed",
          payload: {
            task_id: "PLAN-COM-874::T2",
            role: "coding",
            status: "failed",
          },
        },
        {
          ts: at(12),
          kind: "run/start",
          run_id: "r-with-run-end",
          agent: "coding",
          payload: { task_id: "PLAN-COM-874::T3" },
        },
        {
          ts: at(16),
          kind: "run/end",
          run_id: "r-with-run-end",
          agent: "coding",
          payload: { status: "ok" },
        },
        {
          ts: at(17),
          kind: "task/done",
          payload: { task_id: "PLAN-COM-874::T3", status: "ok" },
        },
      ],
      windowStart: T0,
      now,
    });

    const aborted = data.agentRuns.find((r) => r.id === "PLAN-COM-2782::deploy-test")!;
    expect(aborted).toMatchObject({
      start: Date.parse(at(0)),
      end: Date.parse(at(15)),
      outcome: "aborted",
      reason: "loop_down",
    });
    const abortedDetails = data.details.get("PLAN-COM-2782::deploy-test")!;
    expect(abortedDetails).toMatchObject({
      outcome: "aborted",
      reason: "loop_down",
      duration: "15m 0s",
    });
    expect(renderDetailFields(abortedDetails)).toContainEqual({
      label: "Outcome",
      value: "aborted (loop_down)",
    });

    const taskDone = data.agentRuns.find((r) => r.id === "PLAN-COM-874::T1")!;
    expect(taskDone).toMatchObject({
      start: Date.parse(at(5)),
      end: Date.parse(at(22)),
      outcome: "success",
    });
    expect(data.details.get("PLAN-COM-874::T1")).toMatchObject({
      outcome: "success",
      duration: "17m 0s",
      relatedIds: ["COM-874"],
    });

    const taskFailed = data.agentRuns.find((r) => r.id === "r-task-failed")!;
    expect(taskFailed).toMatchObject({
      start: Date.parse(at(10)),
      end: Date.parse(at(18)),
      outcome: "failed",
    });

    const withRunEnd = data.agentRuns.find((r) => r.id === "r-with-run-end")!;
    expect(withRunEnd).toMatchObject({
      start: Date.parse(at(12)),
      end: Date.parse(at(16)),
      outcome: "success",
    });
  });

  // @implements WID-037
  it("run with dead loop pid ends at last event as lost", () => {
    const now = T0 + 60 * 60_000;
    const data = buildAgentsTimeline({
      events: [
        {
          ts: at(0),
          kind: "run/start",
          run_id: "r-dead",
          agent: "coding",
          payload: { label: "Dead loop run", loop_pid: 81604 },
        },
        {
          ts: at(7),
          kind: "llm/call-finished",
          run_id: "r-dead",
          agent: "coding",
          payload: { model: "claude-sonnet-5-5", cost_usd: 0.05 },
        },
        {
          ts: at(3),
          kind: "run/start",
          run_id: "r-live",
          agent: "coding",
          payload: { label: "Live loop run", loop_pid: 92000 },
        },
        {
          ts: at(8),
          kind: "llm/call-finished",
          run_id: "r-live",
          agent: "coding",
          payload: { model: "claude-sonnet-5-5", cost_usd: 0.02 },
        },
        {
          ts: at(2),
          kind: "run/start",
          run_id: "r-stopped",
          agent: "tester",
          payload: { label: "Stopped loop run", loop_pid: 92001 },
        },
        {
          ts: at(9),
          kind: "llm/call-finished",
          run_id: "r-stopped",
          agent: "tester",
          payload: { model: "claude-sonnet-5-5", cost_usd: 0.01 },
        },
        {
          ts: at(14),
          kind: "loop/stopped",
          payload: { pid: 92001 },
        },
      ],
      windowStart: T0,
      now,
      liveLoopPids: [92000, 92001],
    });

    const dead = data.agentRuns.find((r) => r.id === "r-dead")!;
    expect(dead).toMatchObject({
      start: Date.parse(at(0)),
      end: Date.parse(at(7)),
      outcome: "lost",
    });
    expect(data.details.get("r-dead")).toMatchObject({
      outcome: "lost",
      duration: "7m 0s",
    });

    const live = data.agentRuns.find((r) => r.id === "r-live")!;
    expect(live).toMatchObject({
      start: Date.parse(at(3)),
      end: now,
      outcome: "running",
    });

    const stopped = data.agentRuns.find((r) => r.id === "r-stopped")!;
    expect(stopped).toMatchObject({
      start: Date.parse(at(2)),
      end: Date.parse(at(9)),
      outcome: "lost",
    });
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
