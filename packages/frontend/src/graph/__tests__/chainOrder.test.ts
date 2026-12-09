import { describe, expect, it } from "vitest";
import { chainOrder } from "../chainOrder";
import { scenarioStepList, type ModelElement } from "../../views/interaction/interactionModel";

const step = (id: string, nxt?: string): ModelElement => ({
  id, title: id, aspect: "user_scenarios", element_type: "step",
  relationships: nxt ? { next_step: [{ target: nxt }] } : undefined,
});

describe("chainOrder", () => {
  it("follows next links from the head, then leftovers in input order", () => {
    const nodes = [step("C"), step("A", "B"), step("B", "C"), step("X")];
    const nextOf = (n: ModelElement) => n.relationships?.next_step?.[0]?.target;
    expect(chainOrder(nodes, nextOf).map((n) => n.id)).toEqual(["A", "B", "C", "X"]);
  });
  it("tolerates fan-out: every target is visited after its source", () => {
    const nodes = [step("A"), step("B"), step("C")];
    const fan = (n: ModelElement) => (n.id === "A" ? ["B", "C"] : undefined);
    expect(chainOrder(nodes, fan).map((n) => n.id)).toEqual(["A", "B", "C"]);
  });
  it("fan-out: every step once, depth-first by role label then id", () => {
    const branch = (target: string, role?: string) => ({ target, role });
    const steps: ModelElement[] = [
      { ...step("A"), relationships: { next_step: [branch("D", "yes"), branch("C"), branch("B", "no"), branch("E", "no")] } },
      step("B", "F"), step("C"), step("D", "F"), step("E"), step("F"),
    ];
    const scenario: ModelElement = { id: "S", title: "S", aspect: "user_scenarios", element_type: "scenario", children: steps.map((s) => s.id) };
    const byId = new Map([scenario, ...steps].map((e) => [e.id, e]));
    // unlabelled C first, then "no" (B before E, F under B), then "yes"
    expect(scenarioStepList(scenario, byId).map((s) => s.id)).toEqual(["A", "C", "B", "F", "E", "D"]);
  });
  it("chainOrder merge: a step with two predecessors is visited once", () => {
    const nodes = [step("A", "C"), step("B", "C"), step("C")];
    const ids = chainOrder(nodes, (n) => n.relationships?.next_step?.[0]?.target).map((n) => n.id);
    expect(ids).toHaveLength(3);
    expect(new Set(ids).size).toBe(3);
    expect(ids.indexOf("C")).toBeGreaterThan(ids.indexOf("A"));
  });
  it("terminates on cycles", () => {
    const nodes = [step("A", "B"), step("B", "A")];
    expect(chainOrder(nodes, (n) => n.relationships?.next_step?.[0]?.target).map((n) => n.id)).toEqual(["A", "B"]);
  });
  const scen = (steps: ModelElement[]) => {
    const scenario: ModelElement = { id: "S", title: "S", aspect: "user_scenarios", element_type: "scenario", children: steps.map((s) => s.id) };
    return { scenario, byId: new Map([scenario, ...steps].map((e) => [e.id, e])) };
  };
  it("parity: unchained steps keep input order in chainOrder; the step list leaves them out", () => {
    const steps = [step("B"), step("A"), step("C")];
    const { scenario, byId } = scen(steps);
    expect(chainOrder(steps, () => undefined).map((s) => s.id)).toEqual(["B", "A", "C"]);
    expect(scenarioStepList(scenario, byId)).toEqual([]);
  });
  it("parity: a broken next_step (missing target) is ignored", () => {
    const steps = [step("A", "GONE"), step("B", "A")];
    const { scenario, byId } = scen(steps);
    const ids = scenarioStepList(scenario, byId).map((s) => s.id);
    expect(ids).toEqual(["B", "A"]);
    expect(chainOrder(steps, (n) => n.relationships?.next_step?.[0]?.target).map((n) => n.id)).toEqual(ids);
  });
  it("merge-back after fan-out: the join step appears once", () => {
    const fan = { A: ["B", "C"], B: ["D"], C: ["D"] } as Record<string, string[]>;
    const nodes = ["A", "B", "C", "D"].map((id) => step(id));
    expect(chainOrder(nodes, (n) => fan[n.id]).map((n) => n.id)).toEqual(["A", "B", "D", "C"]);
  });
  it("cycle with fan-out terminates with every step once", () => {
    const fan = { A: ["B", "C"], B: ["A"], C: ["B"] } as Record<string, string[]>;
    const nodes = ["A", "B", "C"].map((id) => step(id));
    expect(chainOrder(nodes, (n) => fan[n.id]).map((n) => n.id)).toEqual(["A", "B", "C"]);
  });
  it("parity: scenarioStepList returns the chainOrder of the linked steps", () => {
    const steps = [step("C"), step("A", "B"), step("B", "C")];
    const scenario: ModelElement = { id: "S", title: "S", aspect: "user_scenarios", element_type: "scenario", children: ["C", "A", "B"] };
    const byId = new Map([scenario, ...steps].map((e) => [e.id, e]));
    const expected = chainOrder(steps, (n) => n.relationships?.next_step?.[0]?.target).map((n) => n.id);
    expect(scenarioStepList(scenario, byId).map((s) => s.id)).toEqual(expected);
  });
});
