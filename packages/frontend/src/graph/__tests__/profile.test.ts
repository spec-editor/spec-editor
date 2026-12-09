import { describe, expect, it } from "vitest";
import { applyProfile, deriveProfiles, type GraphProfile } from "../profile";
import type { ElementSummary } from "../types";

function el(
  id: string,
  aspect: string,
  element_type: string,
  relationships: ElementSummary["relationships"] = {},
): ElementSummary {
  return {
    id, aspect, element_type, title: id, status: "draft", parent: null,
    children: [], relationships, derived_from: [], tags: [],
  };
}

const elements = [
  el("MET-1", "metrics", "metric", { measures: [{ role: "measures", target: "COM-1" }] }),
  el("MET-2", "metrics", "kpi"),
  el("WID-1", "user_interface", "widget", { shows: [{ role: "shows", target: "MET-1" }] }),
  el("COM-1", "modules", "component", { depends_on: [{ role: "depends_on", target: "COM-2" }] }),
  el("COM-2", "modules", "module", { depends_on: [] }),
  el("PHS-1", "waterfall_phases", "phase", { precedes: [{ role: "precedes", target: "PHS-2" }] }),
];

describe("derived default profiles", () => {
  const profiles = deriveProfiles(elements);
  const get = (a: string) => profiles.find((p) => p.aspect === a)!;

  it("returns one profile per aspect", () => {
    expect(profiles.map((p) => p.aspect)).toEqual([
      "metrics", "user_interface", "modules", "waterfall_phases",
    ]);
  });

  it("metrics: nodes are element types, edges sourced there", () => {
    expect(get("metrics")).toMatchObject({ nodes: ["kpi", "metric"], edges: ["measures"], layout: "layered" });
  });

  it("user_interface profile", () => {
    expect(get("user_interface")).toMatchObject({ nodes: ["widget"], edges: ["shows"], layout: "layered" });
  });

  it("modules ignores empty relationship lists", () => {
    expect(get("modules")).toMatchObject({ nodes: ["component", "module"], edges: ["depends_on"], layout: "layered" });
  });

  it("foreign methodology aspect", () => {
    expect(get("waterfall_phases")).toMatchObject({ nodes: ["phase"], edges: ["precedes"], layout: "layered" });
  });
});

describe("applyProfile", () => {
  const ent = (id: string, parent: string | null, type: string, rels: ElementSummary["relationships"] = {}, attributes?: Record<string, unknown>): ElementSummary => ({
    ...el(id, "data_entities", type, rels), parent, attributes,
  });
  const elems = [
    ent("E1", null, "entity"),
    ent("E2", null, "entity", { depends_on: [{ role: "depends_on", target: "E1" }] }),
    ent("F1", "E1", "field", {}, { data_type: "int", required: true, extra: 1 }),
    ent("F2", "E2", "field", { references: [{ role: "references", target: "F1" }] }, { data_type: "text" }),
  ];
  const profile: GraphProfile = {
    id: "er", aspect: "data_entities", nodes: ["entity"], edges: ["references"], layout: "er",
    embed: { child: "field", rows: ["data_type", "required"] },
  };
  const model = applyProfile(profile, elems);

  it("folds embed children into rows", () => {
    expect(model.nodes.map((n) => n.id)).toEqual(["E1", "E2"]);
    expect(model.nodes[0].rows).toEqual([{ id: "F1", title: "F1", values: { data_type: "int", required: true } }]);
  });

  it("keeps only profile edges and lifts field edges with a row marker", () => {
    expect(model.edges).toHaveLength(1);
    expect(model.edges[0]).toMatchObject({ source: "E2", target: "E1", relType: "references", rowMarker: "F2" });
  });

  it("keeps flow edges", () => {
    const flow = applyProfile({ ...profile, embed: undefined, nodes: ["entity"], edges: [], flow: "depends_on", layout: "flow" }, elems);
    expect(flow.edges.map((e) => e.relType)).toEqual(["depends_on"]);
  });

  it("flags gateway on several outgoing and merge on several incoming flow edges", () => {
    const steps = [
      el("A", "scenarios", "step", { precedes: [{ role: "precedes", target: "B" }, { role: "precedes", target: "C" }] }),
      el("B", "scenarios", "step", { precedes: [{ role: "precedes", target: "D" }] }),
      el("C", "scenarios", "step", { precedes: [{ role: "precedes", target: "D" }] }),
      el("D", "scenarios", "step"),
    ];
    const flow: GraphProfile = { id: "p", aspect: "scenarios", nodes: ["step"], edges: [], flow: "precedes", layout: "flow" };
    const by = new Map(applyProfile(flow, steps).nodes.map((n) => [n.id, n]));
    expect([by.get("A")!.gateway, by.get("A")!.merge]).toEqual([true, undefined]);
    expect([by.get("B")!.gateway, by.get("B")!.merge]).toEqual([undefined, undefined]);
    expect([by.get("D")!.gateway, by.get("D")!.merge]).toEqual([undefined, true]);
  });
  it("scopes nodes to the children of scopeId", () => {
    const steps = [
      { ...el("DSC-1", "scenarios", "scenario") },
      { ...el("S1", "scenarios", "step", { precedes: [{ role: "precedes", target: "S2" }] }), parent: "DSC-1" },
      { ...el("S2", "scenarios", "step"), parent: "DSC-1" },
      { ...el("S3", "scenarios", "step"), parent: "DSC-2" },
    ];
    const flow: GraphProfile = { id: "p", aspect: "scenarios", nodes: ["step"], edges: [], flow: "precedes", layout: "flow" };
    const scoped = applyProfile(flow, steps, "DSC-1");
    expect(scoped.nodes.map((n) => n.id)).toEqual(["S1", "S2"]);
    expect(scoped.edges).toHaveLength(1);
  });
});
