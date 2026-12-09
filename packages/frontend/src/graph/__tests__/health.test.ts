import { describe, expect, it } from "vitest";
import { buildGraph } from "../model";
import { computeHealth, applyHealth } from "../health";
import { healthFixtureElements } from "./fixtures";

describe("computeHealth", () => {
  const model = buildGraph(healthFixtureElements());
  const health = computeHealth(model);

  it("flags open SRC-BUG-* elements as bug", () => {
    expect(health.get("SRC-BUG-041")).toBe("bug");
    expect(health.get("SRC-BUG-002")).toBe("bug");
  });

  it("does not flag a deprecated (closed) bug as bug", () => {
    expect(health.get("SRC-BUG-999")).not.toBe("bug");
    expect(health.get("SRC-BUG-999")).toBe("deprecated");
  });

  it("flags the direct target of a `violates` edge as violated", () => {
    expect(health.get("REQ-VIOLATED")).toBe("violated");
  });

  it("falls back to derived_from when the bug has no violates edge", () => {
    expect(health.get("REQ-VIOLATED-FALLBACK")).toBe("violated");
  });

  it("flags implementations of a violated requirement as affected", () => {
    expect(health.get("IMPL-AFFECTED")).toBe("affected");
  });

  it("flags leaf requirements with no implements/tested_by as hole", () => {
    expect(health.get("REQ-HOLE")).toBe("hole");
    expect(health.get("REQ-CHILD")).toBe("hole");
  });

  it("does not flag a requirement with children as a hole", () => {
    // REQ-PARENT has a child (REQ-CHILD) so it is not a "leaf" — even though
    // it has no implements/tested_by edges of its own.
    expect(health.get("REQ-PARENT")).toBe("ok");
  });

  it("flags deprecated non-requirement nodes as deprecated", () => {
    expect(health.get("IMPL-DEPRECATED")).toBe("deprecated");
  });

  it("flags fully covered requirements and their implementation as ok", () => {
    expect(health.get("REQ-OK")).toBe("ok");
    expect(health.get("IMPL-OK")).toBe("ok");
    expect(health.get("TEST-OK")).toBe("ok");
  });

  it("assigns a health value to every node", () => {
    expect(health.size).toBe(model.nodes.length);
  });

  it("respects precedence: violated beats hole for the same node", () => {
    // REQ-VIOLATED is a childless "modules" node with no implements/tested_by
    // edges either — it would qualify as a hole too, but violated wins.
    expect(health.get("REQ-VIOLATED")).toBe("violated");
  });
});

describe("applyHealth", () => {
  it("writes health onto a copy of the model without mutating the input", () => {
    const model = buildGraph(healthFixtureElements());
    const health = computeHealth(model);
    const before = model.nodes.map((n) => n.health);

    const updated = applyHealth(model, health);

    expect(model.nodes.map((n) => n.health)).toEqual(before); // unmutated
    for (const node of updated.nodes) {
      expect(node.health).toBe(health.get(node.id));
    }
  });
});

describe("computeHealth with @implements bindings", () => {
  it("never flags a bound requirement leaf as a hole", () => {
    const model = buildGraph(healthFixtureElements());
    expect(computeHealth(model).get("REQ-HOLE")).toBe("hole");
    expect(computeHealth(model, new Set(["REQ-HOLE"])).get("REQ-HOLE")).not.toBe("hole");
  });
});
