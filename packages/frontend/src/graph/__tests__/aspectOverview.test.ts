/**
 * @implements WID-081
 *
 * The aspect overview shows only top-level elements, capped with a "+N more"
 * node, bundles cross-aspect edges and expands one level in place.
 */
import { describe, expect, it } from "vitest";
import { buildAspectOverview, OVERVIEW_MAX_NODES } from "../aspectOverview";
import type { ElementSummary, GraphModel } from "../types";

function el(id: string, aspect: string, parent: string | null = null): ElementSummary {
  return {
    id, aspect, element_type: "requirement", title: id, status: "reviewed",
    parent, children: [], relationships: {}, derived_from: [], tags: [],
  };
}

describe("buildAspectOverview", () => {
  const elements = [
    el("A-1", "a"), el("A-1.1", "a", "A-1"), el("A-1.2", "a", "A-1"), el("A-2", "a"),
    el("B-1", "b"),
  ];
  const model: GraphModel = {
    nodes: elements.map((e) => ({
      id: e.id, title: e.title, aspect: e.aspect, element_type: e.element_type,
      status: e.status, health: "ok", degree: 0,
    })),
    edges: [
      { id: "1", source: "A-1.1", target: "B-1", relType: "x" },
      { id: "2", source: "A-1.2", target: "B-1", relType: "x" },
    ],
    dangling: [],
  };

  it("shows only top-level elements of the aspect and expands one level", () => {
    const top = buildAspectOverview(elements, model, { aspect: "a", parent: null });
    expect(top.nodes.map((n) => n.id).sort()).toEqual(["A-1", "A-2"]);
    const inner = buildAspectOverview(elements, model, { aspect: "a", parent: "A-1" });
    expect(inner.nodes.map((n) => n.id).sort()).toEqual(["A-1.1", "A-1.2"]);
    expect([top.total, inner.total]).toEqual([4, 2]);
  });

  it("bundles cross-aspect edges per aspect pair with a count", () => {
    const all = buildAspectOverview(elements, model, { aspect: null, parent: null });
    expect(all.edges).toEqual([{ source: "a", target: "b", relType: "x", count: 2 }]);
  });

  it("caps nodes and adds a '+N more' node", () => {
    const many = Array.from({ length: OVERVIEW_MAX_NODES + 5 }, (_, i) => el(`T-${i}`, "t"));
    const res = buildAspectOverview(many, { nodes: [], edges: [], dangling: [] }, { aspect: "t", parent: null });
    expect(res.nodes).toHaveLength(OVERVIEW_MAX_NODES + 1);
    expect(res.nodes.at(-1)?.label).toBe("+5 more");
    expect([res.total, res.hiddenElements]).toEqual([OVERVIEW_MAX_NODES + 5, 5]);
  });

  /** @implements REQ-192 */
  it("counts a cross-aspect child in its own aspect, as Spec does", () => {
    const els = [el("A", "a"), el("B", "b", "A")];
    expect(buildAspectOverview(els, { nodes: [], edges: [], dangling: [] }, { aspect: "a", parent: null }).total).toBe(1);
    const b = buildAspectOverview(els, { nodes: [], edges: [], dangling: [] }, { aspect: "b", parent: null });
    expect(b.total).toBe(1);
    expect(b.nodes.map((n) => n.id)).toEqual(["B"]);
  });
});
