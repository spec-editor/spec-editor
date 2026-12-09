import { describe, expect, it } from "vitest";
import {
  buildSequenceSource,
  chooseDefaultScenario,
  eligibleScenarios,
  linkedLanes,
  parseInteractionParams,
  scenarioStepList,
  serializeInteractionParams,
  type ModelElement,
} from "../interactionModel";

const rel = (type: string, target: string) => ({ [type]: [{ target }] });
const el = (id: string, extra: Partial<ModelElement> = {}): ModelElement => ({
  id, title: id, aspect: "x", element_type: "t", ...extra,
});
const els = [
  el("S", { children: ["A", "B"] }),
  el("B", { element_type: "step" }),
  el("A", { element_type: "step", relationships: { ...rel("next_step", "B"), ...rel("interacts_with", "M1") } }),
  el("M1", { relationships: rel("calls", "M2") }),
  el("M2"),
];
const byId = new Map(els.map((e) => [e.id, e]));

describe("interaction model", () => {
  it("skips empty and unlinked scenarios, including remembered ones, when choosing a default", () => {
    const scenarios = [el("EMPTY"), el("UNLINKED", { children: ["U1", "U2"] }), els[0]];
    const all = [...scenarios, ...els.slice(1),
      el("U1", { element_type: "step", relationships: rel("next_step", "U2") }),
      el("U2", { element_type: "step" }),
    ];
    const rule = { maxHops: 1, relTypes: ["interacts_with"] };
    expect(chooseDefaultScenario(scenarios, all, rule, null)?.id).toBe("S");
    expect(chooseDefaultScenario(scenarios, all, rule, "EMPTY")?.id).toBe("S");
    expect(chooseDefaultScenario(scenarios, all, rule, "UNLINKED")?.id).toBe("S");
  });
  it("prefers a scenario with events in Run and preserves a drawable remembered scenario", () => {
    const second = el("SECOND", { children: ["C", "D"] });
    const scenarios = [els[0], second];
    const all = [...els, second,
      el("C", { element_type: "step", relationships: { ...rel("next_step", "D"), ...rel("interacts_with", "M2") } }),
      el("D", { element_type: "step" }),
    ];
    const rule = { maxHops: 1, relTypes: ["interacts_with"] };
    expect(chooseDefaultScenario(scenarios, all, rule, "SECOND")?.id).toBe("SECOND");
    expect(chooseDefaultScenario([...scenarios].reverse(), all, rule, null)?.id).toBe("S");
    expect(chooseDefaultScenario(scenarios, all, rule, "S", [{ element_id: "M2", ts: "2026-10-21T12:00:00Z" }])?.id).toBe("SECOND");
    expect(chooseDefaultScenario(scenarios, all, rule, null, [])?.id).toBe("S");
    expect(chooseDefaultScenario([], [], rule, null)).toBeUndefined();
  });
  it("defaults only to eligible scenarios and retains archive choices only when requested", () => {
    const scenarios = [
      el("OLD", { aspect: "user_scenarios", status: "deprecated" }),
      el("ARC", { aspect: "user_scenarios", archived: true }),
      el("LIVE", { aspect: "user_scenarios", status: "active" }),
    ];
    expect(eligibleScenarios(scenarios).map((s) => s.id)).toEqual(["LIVE"]);
    expect(eligibleScenarios(scenarios, true).map((s) => s.id)).toEqual(["OLD", "ARC", "LIVE"]);
  });
  it("orders steps by next_step", () => {
    expect(scenarioStepList(byId.get("S")!, byId).map((s) => s.id)).toEqual(["A", "B"]);
  });
  it("link rule honours hops and relationship types", () => {
    const rule = { maxHops: 1, relTypes: ["interacts_with"] };
    expect(linkedLanes("A", ["M1", "M2"], els, rule)).toEqual(["M1"]);
    expect(linkedLanes("A", ["M1", "M2"], els, { maxHops: 2, relTypes: ["interacts_with", "calls"] })).toEqual(["M1", "M2"]);
  });
  it("round-trips url state next to time/media", () => {
    const st = { lanes: ["M1", "M2"], scenario: "S", rule: { maxHops: 2, relTypes: ["calls"] } };
    const search = serializeInteractionParams(st, "?time=design&media=dynamic");
    expect(search).toContain("time=design&media=dynamic");
    expect(parseInteractionParams(search)).toEqual(st);
  });
  it("draws the branches of a step as alt/opt fragments, or lists them in a note", async () => {
    const st = (id: string, next: { target: string; role?: string }[] = []): ModelElement =>
      el(id, { element_type: "step", relationships: { next_step: next, interacts_with: [{ target: "M1" }, { target: "M2" }] } });
    const steps = [
      st("A", [{ target: "B", role: "approved" }, { target: "C", role: "rejected" }, { target: "D", role: "relates_to" }]),
      st("B"), st("C"), st("D"),
    ];
    const all = [...steps, el("M1"), el("M2")];
    const rule = { maxHops: 1, relTypes: ["interacts_with"] };
    const src = buildSequenceSource([all[4], all[5]], steps, all, rule);
    expect(src.split("\n").slice(3).map((l) => l.trim())).toEqual([
      "L0->>L1: 1. A A",
      "opt", "L0->>L1: 2. D D", "end",
      "alt approved", "L0->>L1: 3. B B",
      "else rejected", "L0->>L1: 4. C C",
      "end",
    ]);
    const mermaid = (await import("mermaid")).default;
    expect(await mermaid.parse(src, { suppressErrors: true })).toBeTruthy();
    const flat = buildSequenceSource([all[4], all[5]], steps, all, rule, undefined, false);
    expect(flat).not.toMatch(/\b(alt|opt|else)\b/);
    expect(flat).toContain("Note over L0: A branches to D, approved → B, rejected → C");
    expect(await mermaid.parse(flat, { suppressErrors: true })).toBeTruthy();
  });
  it("buildSequenceSource draws a merging scenario once per step and parses", async () => {
    const st = (id: string, next: { target: string; role?: string }[] = []): ModelElement =>
      el(id, { element_type: "step", relationships: { next_step: next, interacts_with: [{ target: "M1" }, { target: "M2" }] } });
    const steps = [
      st("A", [{ target: "B", role: "yes" }, { target: "C", role: "no" }]),
      st("B", [{ target: "D" }]), st("C", [{ target: "D" }]), st("D", [{ target: "A" }]),
    ];
    const all = [...steps, el("M1"), el("M2")];
    const rule = { maxHops: 1, relTypes: ["interacts_with"] };
    const src = buildSequenceSource([all[4], all[5]], steps, all, rule);
    expect(src.split("\n").slice(3).map((l) => l.trim())).toEqual([
      "L0->>L1: 1. A A",
      "alt no", "L0->>L1: 2. C C", "L0->>L1: 3. D D",
      "else yes", "L0->>L1: 4. B B",
      "end",
    ]);
    const mermaid = (await import("mermaid")).default;
    expect(await mermaid.parse(src, { suppressErrors: true })).toBeTruthy();
  });
  it("builds a sequence diagram", () => {
    const src = buildSequenceSource([els[3], els[4]], [els[2]], els, { maxHops: 2, relTypes: ["interacts_with", "calls"] });
    expect(src).toContain("L0->>L1: 1. A A");
  });
});
