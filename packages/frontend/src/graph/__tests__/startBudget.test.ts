/**
 * @implements WID-077
 *
 * The Trace map opens on a limited node set and widens only by an explicit,
 * reversible step.
 */
import { describe, expect, it } from "vitest";
import { applyStartBudget, availableScopes, stepScope } from "../startBudget";
import type { GraphModel, GraphNodeData } from "../types";
import { TRACE_MAP_BUDGET } from "@/config/uiPresentation";

function node(id: string, aspect: string, degree = 0): GraphNodeData {
  return {
    id,
    title: id,
    aspect,
    element_type: "requirement",
    status: "reviewed",
    health: "ok",
    degree,
  };
}

/** A hub ("REQ-1") with two neighbours, plus a disconnected tail of nodes. */
function model(tailSize: number): GraphModel {
  const nodes = [
    node("REQ-1", "non_functional", 2),
    node("COM-1", "modules", 1),
    node("COM-2", "modules", 1),
    ...Array.from({ length: tailSize }, (_, i) => node(`SRC-${i}`, "sources")),
  ];
  return {
    nodes,
    edges: [
      { id: "e1", source: "REQ-1", target: "COM-1", relType: "implements" },
      { id: "e2", source: "REQ-1", target: "COM-2", relType: "implements" },
    ],
    dangling: [],
  };
}

describe("start budget", () => {
  it("opens on the neighbourhood of the selected element", () => {
    const shown = applyStartBudget(model(50), { scope: "start", selectedId: "REQ-1" });
    expect(shown.nodes.map((n) => n.id).sort()).toEqual(["COM-1", "COM-2", "REQ-1"]);
  });

  it("opens on a default-size slice when nothing is selected", () => {
    const full = model(500);
    const shown = applyStartBudget(full, { scope: "start", selectedId: null });
    expect(shown.nodes).toHaveLength(TRACE_MAP_BUDGET.defaultSliceSize);
    expect(shown.nodes.length).toBeLessThan(full.nodes.length);
    // Most connected first — the hub and its neighbours are never cut.
    expect(shown.nodes.map((n) => n.id)).toContain("REQ-1");
  });

  it("leaves a graph smaller than the slice untouched", () => {
    const full = model(2);
    expect(applyStartBudget(full, { scope: "start", selectedId: null })).toBe(full);
  });

  it("widens one hop further, then to the aspect, then to the whole graph", () => {
    const full = model(30);
    const aspect = applyStartBudget(full, { scope: "aspect", selectedId: "COM-1" });
    expect(aspect.nodes.map((n) => n.id).sort()).toEqual(["COM-1", "COM-2"]);
    expect(applyStartBudget(full, { scope: "graph", selectedId: "COM-1" })).toBe(full);
  });

  it("is reversible — narrowing recomputes the start budget from the full model", () => {
    const full = model(30);
    const start = applyStartBudget(full, { scope: "start", selectedId: "REQ-1" });
    const widened = applyStartBudget(full, { scope: "graph", selectedId: "REQ-1" });
    const backAgain = applyStartBudget(full, { scope: "start", selectedId: "REQ-1" });
    expect(widened.nodes.length).toBeGreaterThan(start.nodes.length);
    expect(backAgain.nodes.map((n) => n.id)).toEqual(start.nodes.map((n) => n.id));
  });
});

describe("expansion ladder", () => {
  it("offers neighbours and aspect only with a selection", () => {
    expect(availableScopes(true)).toEqual(["start", "neighbours", "aspect", "graph"]);
    expect(availableScopes(false)).toEqual(["start", "graph"]);
  });

  it("steps forward and back, and stops at both ends", () => {
    expect(stepScope("start", 1, true)).toBe("neighbours");
    expect(stepScope("neighbours", -1, true)).toBe("start");
    expect(stepScope("start", -1, true)).toBeNull();
    expect(stepScope("graph", 1, true)).toBeNull();
  });
});
