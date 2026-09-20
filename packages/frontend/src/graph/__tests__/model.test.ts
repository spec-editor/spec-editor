import { describe, expect, it } from "vitest";
import { buildGraph } from "../model";
import { computeHealth } from "../health";
import { applyFilters } from "../filters";
import { healthFixtureElements, generateLargeElementSet } from "./fixtures";
import type { ElementSummary } from "../types";

describe("buildGraph", () => {
  it("creates one node per element", () => {
    const model = buildGraph(healthFixtureElements());
    expect(model.nodes).toHaveLength(13);
    expect(new Set(model.nodes.map((n) => n.id)).size).toBe(13);
  });

  it("builds edges from relationships, parent, and derived_from", () => {
    const model = buildGraph(healthFixtureElements());

    const violates = model.edges.filter((e) => e.relType === "violates");
    expect(violates).toEqual([
      expect.objectContaining({
        source: "SRC-BUG-041",
        target: "REQ-VIOLATED",
        relType: "violates",
      }),
    ]);

    const parentEdges = model.edges.filter((e) => e.relType === "parent");
    expect(parentEdges).toEqual([
      expect.objectContaining({
        source: "REQ-PARENT",
        target: "REQ-CHILD",
        relType: "parent",
      }),
    ]);

    const derivedFrom = model.edges.filter((e) => e.relType === "derived_from");
    expect(derivedFrom).toEqual([
      expect.objectContaining({
        source: "REQ-VIOLATED-FALLBACK",
        target: "SRC-BUG-002",
        relType: "derived_from",
      }),
    ]);
  });

  it("dedupes edges by (source, target, relType)", () => {
    const elements: ElementSummary[] = [
      {
        id: "A",
        aspect: "modules",
        element_type: "requirement",
        title: "A",
        status: "confirmed",
        parent: null,
        children: [],
        relationships: {
          implements: [
            { role: "implements", target: "B" },
            { role: "implements", target: "B" }, // exact duplicate
          ],
        },
        derived_from: [],
        tags: [],
      },
      {
        id: "B",
        aspect: "modules",
        element_type: "requirement",
        title: "B",
        status: "confirmed",
        parent: null,
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
      },
    ];
    const model = buildGraph(elements);
    expect(model.edges).toHaveLength(1);
  });

  it("skips edges with a missing endpoint but records them as dangling", () => {
    const elements: ElementSummary[] = [
      {
        id: "A",
        aspect: "modules",
        element_type: "requirement",
        title: "A",
        status: "confirmed",
        parent: null,
        children: [],
        relationships: {
          implements: [{ role: "implements", target: "GHOST" }],
        },
        derived_from: [],
        tags: [],
      },
    ];
    const model = buildGraph(elements);
    expect(model.edges).toHaveLength(0);
    expect(model.dangling).toEqual([
      expect.objectContaining({
        source: "A",
        target: "GHOST",
        relType: "implements",
        missing: "target",
      }),
    ]);
  });

  it("computes node degree from resolvable edges only", () => {
    const model = buildGraph(healthFixtureElements());
    const bug = model.nodes.find((n) => n.id === "SRC-BUG-041")!;
    // SRC-BUG-041 --violates--> REQ-VIOLATED is its only edge.
    expect(bug.degree).toBe(1);
  });

  it("runs buildGraph + computeHealth + applyFilters on 500 nodes fast", () => {
    const elements = generateLargeElementSet(500);
    const start = performance.now();
    const model = buildGraph(elements);
    const health = computeHealth(model);
    const withHealth = {
      ...model,
      nodes: model.nodes.map((n) => ({ ...n, health: health.get(n.id) ?? n.health })),
    };
    const filtered = applyFilters(withHealth, {
      aspects: new Set(["modules", "implementation"]),
      onlyUnhealthy: false,
    });
    const elapsed = performance.now() - start;

    // eslint-disable-next-line no-console
    console.log(
      `[perf] buildGraph+computeHealth+applyFilters: ${elapsed.toFixed(2)}ms ` +
        `(nodes=${model.nodes.length}, edges=${model.edges.length}, filtered=${filtered.nodes.length})`,
    );

    expect(model.nodes).toHaveLength(500);
    expect(model.edges.length).toBeGreaterThan(800);
    // Target is <200ms; a generous CI margin avoids flakiness on slow runners.
    expect(elapsed).toBeLessThan(2000);
  });
});
