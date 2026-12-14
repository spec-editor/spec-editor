/**
 * @implements REQ-056
 *
 * The legend of a graphical view lists what its displayed data uses — no
 * more, no less — and every key a view can produce is explained by the
 * presentation config.
 */
import { describe, expect, it } from "vitest";
import { orgGraphLegendKeys, traceMapLegendKeys } from "../legendKeys";
import { timelineLegendKeys } from "@/views/timeline/legendKeys";
import { legendKeys } from "@/config/uiPresentation";
import type { GraphModel, GraphNodeData, HealthStatus } from "../types";

function node(id: string, health: HealthStatus, status = "reviewed"): GraphNodeData {
  return {
    id,
    title: id,
    aspect: "modules",
    element_type: "component",
    status,
    health,
    degree: 1,
  };
}

const EMPTY: GraphModel = { nodes: [], edges: [], dangling: [] };

describe("trace map legend keys", () => {
  it("reports only the health states, shapes and edge types in the model", () => {
    const model: GraphModel = {
      nodes: [node("COM-1", "ok"), node("SRC-BUG-1", "bug")],
      edges: [
        { id: "e1", source: "SRC-BUG-1", target: "COM-1", relType: "violates" },
        { id: "e2", source: "COM-1", target: "SRC-BUG-1", relType: "references" },
      ],
      dangling: [],
    };
    expect(traceMapLegendKeys(model)).toEqual(
      new Set([
        "health:ok",
        "health:bug",
        "shape:element",
        "shape:bug",
        "edge:violates",
        "edge:other",
      ]),
    );
  });

  it("explains nothing for an empty graph", () => {
    expect(traceMapLegendKeys(EMPTY).size).toBe(0);
  });

  it("only produces keys the config can explain", () => {
    const known = new Set(legendKeys("traceMap"));
    const model: GraphModel = {
      nodes: (["ok", "violated", "affected", "hole", "bug", "deprecated"] as HealthStatus[]).map(
        (h, i) => node(`N-${i}`, h),
      ),
      edges: [
        { id: "e1", source: "N-0", target: "N-1", relType: "implements" },
        { id: "e2", source: "N-1", target: "N-2", relType: "tested_by" },
        { id: "e3", source: "N-2", target: "N-3", relType: "parent" },
      ],
      dangling: [],
    };
    for (const key of traceMapLegendKeys(model)) expect(known).toContain(key);
  });
});

describe("org graph legend keys", () => {
  it("separates healthy, warned, failing and paused agents plus delegation", () => {
    const model: GraphModel = {
      nodes: [node("analyst", "ok"), node("coder", "affected"), node("qa", "ok", "deprecated")],
      edges: [{ id: "e1", source: "analyst", target: "coder", relType: "delegates" }],
      dangling: [],
    };
    expect(orgGraphLegendKeys(model)).toEqual(
      new Set(["agent:ok", "agent:affected", "agent:paused", "edge:delegates"]),
    );
    const known = new Set(legendKeys("orgGraph"));
    for (const key of orgGraphLegendKeys(model)) expect(known).toContain(key);
  });
});

describe("timeline legend keys", () => {
  it("maps run outcomes onto config entries and never yields deploy, incident or no-time", () => {
    const keys = timelineLegendKeys({
      agentRuns: [
        { outcome: "success" },
        { outcome: "stopped_stall" },
        { outcome: "aborted" },
        { outcome: "lost" },
      ],
    });
    expect(keys).toEqual(new Set(["run:success", "run:stopped", "run:aborted", "run:lost"]));
    const known = new Set(legendKeys("timeline"));
    for (const key of keys) expect(known).toContain(key);
  });

  it("explains nothing when there is nothing plotted", () => {
    expect(timelineLegendKeys({}).size).toBe(0);
  });
});
