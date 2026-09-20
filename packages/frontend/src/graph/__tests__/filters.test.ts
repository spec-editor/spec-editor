import { describe, expect, it } from "vitest";
import { applyFilters } from "../filters";
import type { GraphModel } from "../types";

function makeModel(): GraphModel {
  return {
    nodes: [
      { id: "A", title: "Alpha", aspect: "x", element_type: "req", status: "confirmed", health: "ok", degree: 1 },
      { id: "B", title: "Beta", aspect: "y", element_type: "impl", status: "confirmed", health: "violated", degree: 2 },
      { id: "C", title: "Gamma", aspect: "x", element_type: "req", status: "draft", health: "hole", degree: 2 },
      { id: "D", title: "Delta", aspect: "y", element_type: "req", status: "confirmed", health: "ok", degree: 1 },
      { id: "E", title: "Echo", aspect: "z", element_type: "bug", status: "open", health: "bug", degree: 0 },
    ],
    edges: [
      { id: "e1", source: "A", target: "B", relType: "implements" },
      { id: "e2", source: "B", target: "C", relType: "tested_by" },
      { id: "e3", source: "C", target: "D", relType: "parent" },
    ],
    dangling: [
      { source: "A", target: "GHOST", relType: "depends_on", missing: "target" },
    ],
  };
}

describe("applyFilters", () => {
  it("returns everything when no options are given", () => {
    const model = makeModel();
    const result = applyFilters(model, {});
    expect(result.nodes).toHaveLength(5);
    expect(result.edges).toHaveLength(3);
    expect(result.dangling).toHaveLength(1);
  });

  it("filters nodes by aspect and drops edges touching removed nodes", () => {
    const result = applyFilters(makeModel(), { aspects: new Set(["x"]) });
    expect(result.nodes.map((n) => n.id).sort()).toEqual(["A", "C"]);
    expect(result.edges).toHaveLength(0);
    // A is still a dangling edge's source, so it stays informative.
    expect(result.dangling).toHaveLength(1);
  });

  it("filters edges by relType without removing nodes", () => {
    const result = applyFilters(makeModel(), {
      relTypes: new Set(["implements"]),
    });
    expect(result.nodes).toHaveLength(5);
    expect(result.edges.map((e) => e.id)).toEqual(["e1"]);
  });

  it("filters nodes by search on id or title (case-insensitive)", () => {
    const result = applyFilters(makeModel(), { search: "delta" });
    expect(result.nodes.map((n) => n.id)).toEqual(["D"]);
  });

  it("onlyUnhealthy keeps non-ok nodes and their surviving edges", () => {
    const result = applyFilters(makeModel(), { onlyUnhealthy: true });
    expect(result.nodes.map((n) => n.id).sort()).toEqual(["B", "C", "E"]);
    expect(result.edges.map((e) => e.id)).toEqual(["e2"]);
  });

  it("onlyHoles keeps only hole nodes", () => {
    const result = applyFilters(makeModel(), { onlyHoles: true });
    expect(result.nodes.map((n) => n.id)).toEqual(["C"]);
    expect(result.edges).toHaveLength(0);
  });

  it("neighborhoodOf expands from the full edge set regardless of relTypes", () => {
    const result = applyFilters(makeModel(), {
      neighborhoodOf: { id: "C", depth: 1 },
    });
    expect(result.nodes.map((n) => n.id).sort()).toEqual(["B", "C", "D"]);
    expect(result.edges.map((e) => e.id).sort()).toEqual(["e2", "e3"]);
  });

  it("neighborhoodOf with depth 0 keeps only the origin node", () => {
    const result = applyFilters(makeModel(), {
      neighborhoodOf: { id: "C", depth: 0 },
    });
    expect(result.nodes.map((n) => n.id)).toEqual(["C"]);
    expect(result.edges).toHaveLength(0);
  });

  it("neighborhoodOf with an unknown id yields an empty model", () => {
    const result = applyFilters(makeModel(), {
      neighborhoodOf: { id: "NOPE", depth: 2 },
    });
    expect(result.nodes).toHaveLength(0);
    expect(result.edges).toHaveLength(0);
  });

  it("combines multiple filters with AND semantics", () => {
    const result = applyFilters(makeModel(), {
      aspects: new Set(["x", "y"]),
      onlyUnhealthy: true,
    });
    // aspects keeps A,B,C,D; onlyUnhealthy narrows to B,C
    expect(result.nodes.map((n) => n.id).sort()).toEqual(["B", "C"]);
    expect(result.edges.map((e) => e.id)).toEqual(["e2"]);
  });
});
