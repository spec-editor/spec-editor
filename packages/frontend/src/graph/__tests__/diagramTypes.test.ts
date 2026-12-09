import { describe, expect, it } from "vitest";
import { listApplicableTypes, loadDiagramCatalog } from "../diagramCatalog";
import { selectDefaultType } from "../defaultType";
import { breadcrumb, collapseNode, drillDown, drillUp, keepNodeState, levelAddress, parseAddress } from "../drillDown";
import type { ElementSummary } from "../types";

const ids = loadDiagramCatalog().map((t) => t.id);
const el = (id: string, parent?: string) => ({ id, parent, aspect: "a", element_type: "X", title: id, status: "" }) as unknown as ElementSummary;

describe("diagram type catalog", () => {
  it("holds the 11 types and lists them as applicable", () => {
    expect(ids).toHaveLength(11);
    expect(listApplicableTypes({ kinds: ["X"] })).toHaveLength(11);
  });
});

describe("default diagram type per aspect", () => {
  const asp = { name: "a", default_diagram: "er" } as never;
  it("applies the rule order", () => {
    expect(selectDefaultType(asp, ids)).toBe("er");
    expect(selectDefaultType(asp, ids, { pinned: "pie" })).toBe("pie");
    expect(selectDefaultType({ name: "b" } as never, ids, { last: "gantt" })).toBe("gantt");
  });
});

describe("editor drill-down", () => {
  const els = [el("A"), el("B", "A"), el("C", "B")];
  it("drills, builds breadcrumb and address", () => {
    const s = drillDown({ scope: null, selected: null, type: "er" }, "B");
    expect(breadcrumb(els, "C").map((e) => e.id)).toEqual(["A", "B", "C"]);
    expect(parseAddress(levelAddress(s))).toEqual({ scope: "B", type: "er" });
    expect(drillUp(s, els).scope).toBe("A");
  });

  /** @implements COM-1224 — drill_into sets the scope, go_up restores the selection. */
  it("drill_into sets scope and breadcrumb; go_up returns to the parent with the drilled node selected", () => {
    const top = { scope: null, selected: "A", type: "graph" };
    const inA = drillDown(top, "A");
    expect(inA).toMatchObject({ scope: "A", type: "graph" });
    expect(breadcrumb(els, inA.scope).map((e) => e.id)).toEqual(["A"]);
    const inB = drillDown({ ...inA, selected: "B" }, "B");
    expect(breadcrumb(els, inB.scope).map((e) => e.id)).toEqual(["A", "B"]);
    // Up from B: back in A, with B (the node drilled into) selected again.
    expect(drillUp({ ...inB, selected: "C" }, els)).toMatchObject({ scope: "A", selected: "B", type: "graph" });
    expect(drillUp(drillUp({ ...inB, selected: "C" }, els), els)).toMatchObject({ scope: null, selected: "A" });
  });
});

describe("drill-down node state", () => {
  it("collapses with child count and keeps positions", () => {
    const els = [el("A"), el("B", "A")];
    expect(collapseNode({ id: "A" } as never, els, new Map([["B", "error"]]))).toMatchObject({ childCount: 1, childHealth: "error" });
    const m = new Map();
    keepNodeState(m, "A", { B: { x: 1, y: 2 } });
    expect(m.get("A").B).toEqual({ x: 1, y: 2 });
  });
});

describe("uml edge notation", () => {
  it("ends differ between uml-class and er-crowsfoot", async () => {
    const { umlEnds } = await import("@/components/graph/edges/UmlEdge");
    expect(umlEnds("uml-class", "extends").target).toBe("triangle");
    expect(umlEnds("uml-class", "contains").source).toBe("diamond");
    expect(umlEnds("er-crowsfoot", "x")).toMatchObject({ source: "bar", target: "crowfoot" });
  });
});
