import { describe, expect, it } from "vitest";
import { allowedRelTypes, chooseConnectType } from "@/graph/connectRules";
import type { MethodologyResult } from "@/edit/types";

const rt = (name: string, target_aspects: string[], cardinality: string) => ({
  name,
  title: name,
  source_aspects: ["modules"],
  target_aspects,
  cardinality,
});

const M: MethodologyResult = {
  name: "m",
  version: "1",
  aspects: [
    {
      name: "modules",
      title: "Modules",
      element_types: [],
      relationship_types: [
        rt("flow", ["modules"], "many-to-many"),
        rt("owns", ["modules"], "1-to-1"),
        rt("contains", ["modules"], "1-to-many"),
        rt("shows", ["user_interface"], "many-to-many"),
      ],
    },
  ],
};
const A = { id: "A", aspect: "modules" };
const B = { id: "B", aspect: "modules" };
const edge = (relType: string, source: string, target: string) => ({
  id: `${source}-${target}`,
  source,
  target,
  relType,
});
const names = (r: ReturnType<typeof allowedRelTypes>) => r.types.map((t) => t.name);

describe("connectRules", () => {
  it("next_step many-to-many allows a branch and a merge", () => {
    const m: MethodologyResult = {
      ...M,
      aspects: [{ ...M.aspects[0], relationship_types: [rt("next_step", ["modules"], "many-to-many")] }],
    };
    const branch = [edge("next_step", "A", "X")];
    const merge = [edge("next_step", "Y", "B")];
    expect(names(allowedRelTypes(m, A, B, { edges: branch }))).toEqual(["next_step"]);
    expect(names(allowedRelTypes(m, A, B, { edges: merge }))).toEqual(["next_step"]);
  });

  it("next_step many-to-many allows two outgoing and two incoming edges and refuses a foreign target aspect", () => {
    const m: MethodologyResult = {
      ...M,
      aspects: [{ ...M.aspects[0], relationship_types: [rt("next_step", ["modules"], "many-to-many")] }],
    };
    const edges = [
      edge("next_step", "A", "X"),
      edge("next_step", "A", "Y"),
      edge("next_step", "P", "B"),
      edge("next_step", "Q", "B"),
    ];
    expect(names(allowedRelTypes(m, A, B, { edges }))).toEqual(["next_step"]);
    const foreign = allowedRelTypes(m, A, { id: "U", aspect: "user_interface" }, { edges });
    expect(foreign.types).toEqual([]);
    expect(foreign.refusal).toContain("target_aspects");
  });

  it("refuses 1-to-1 and 1-to-many with a message naming the cardinality", () => {
    const only = (name: string, card: string): MethodologyResult => ({
      ...M,
      aspects: [{ ...M.aspects[0], relationship_types: [rt(name, ["modules"], card)] }],
    });
    const one = allowedRelTypes(only("owns", "1-to-1"), A, B, { edges: [edge("owns", "X", "B")] });
    expect(one.types).toEqual([]);
    expect(one.refusal).toContain("1-to-1");
    const many = allowedRelTypes(only("contains", "1-to-many"), A, B, { edges: [edge("contains", "X", "B")] });
    expect(many.types).toEqual([]);
    expect(many.refusal).toContain("1-to-many");
  });

  it("drops types whose target_aspects leave out the target aspect", () => {
    expect(names(allowedRelTypes(M, A, B, { edges: [] }))).not.toContain("shows");
    expect(names(allowedRelTypes(M, A, { id: "U", aspect: "user_interface" }, { edges: [] }))).toEqual(["shows"]);
  });

  it("drops a 1-to-1 type when either endpoint is linked", () => {
    expect(names(allowedRelTypes(M, A, B, { edges: [edge("owns", "X", "B")] }))).not.toContain("owns");
    expect(names(allowedRelTypes(M, A, B, { edges: [edge("owns", "A", "Y")] }))).not.toContain("owns");
    expect(names(allowedRelTypes(M, A, B, { edges: [] }))).toContain("owns");
  });

  it("drops a 1-to-many type when the target has an incoming edge", () => {
    expect(names(allowedRelTypes(M, A, B, { edges: [edge("contains", "X", "B")] }))).not.toContain("contains");
    expect(names(allowedRelTypes(M, A, B, { edges: [edge("contains", "A", "Y")] }))).toContain("contains");
  });

  it("refuses with a message naming the rule", () => {
    const r = allowedRelTypes(M, A, { id: "Z", aspect: "nowhere" }, { edges: [] });
    expect(r.types).toEqual([]);
    expect(r.refusal).toContain("target_aspects");
    const m1: MethodologyResult = {
      ...M,
      aspects: [{ ...M.aspects[0], relationship_types: [rt("owns", ["modules"], "1-to-1")] }],
    };
    expect(allowedRelTypes(m1, A, B, { edges: [edge("owns", "A", "Y")] }).refusal).toContain("1-to-1");
  });
});

describe("chooseConnectType", () => {
  const all = allowedRelTypes(M, A, B, { edges: [] });
  it("prefers the profile flow type, else the first edge type", () => {
    expect(chooseConnectType(all, { flow: "contains", edges: ["owns"] }).defaultType?.name).toBe("contains");
    expect(chooseConnectType(all, { edges: ["owns", "flow"] }).defaultType?.name).toBe("owns");
  });
  it("offers a picker when the default is not allowed", () => {
    const r = allowedRelTypes(M, A, B, { edges: [edge("owns", "A", "Y")] });
    const c = chooseConnectType(r, { flow: "owns", edges: [] });
    expect(c.defaultType).toBeNull();
    expect(c.picker?.map((t) => t.name)).not.toContain("owns");
  });
  it("returns no default and no picker when nothing is allowed", () => {
    const r = allowedRelTypes(M, A, { id: "Z", aspect: "x" }, { edges: [] });
    expect(chooseConnectType(r, { flow: "flow", edges: [] })).toEqual({ defaultType: null });
  });
});
