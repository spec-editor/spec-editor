/**
 * @implements REQ-217 -- views draw every recorded violates link and colour it by state.
 */
import { describe, expect, it } from "vitest";
import { buildGraph } from "../model";
import { buildAspectOverview } from "../aspectOverview";
import { overviewEdgeStroke } from "@/views/AspectOverview";
import { edgeVisualFor } from "@/components/graph/GraphCanvas";
import { colors } from "@/styles/theme";
import type { ElementSummary } from "../types";

const el = (id: string, extra: Partial<ElementSummary> = {}): ElementSummary =>
  ({ id, title: id, element_type: "requirement", aspect: "x", children: [], relationships: {}, ...extra }) as unknown as ElementSummary;

describe("violates links", () => {
  const elements = [
    el("REQ-1"),
    el("BUG-1", { relationships: { violates: [{ role: "r", target: "REQ-1" }] } }),
    el("BUG-2", { relationships: { violates: [{ role: "r", target: "REQ-1", state: "fix_verified" }] } }),
  ];

  it("draws every recorded violates link, none filtered", () => {
    const edges = buildGraph(elements).edges.filter((e) => e.relType === "violates");
    expect(edges.map((e) => e.source).sort()).toEqual(["BUG-1", "BUG-2"]);
    expect(edges.find((e) => e.source === "BUG-2")?.state).toBe("fix_verified");
  });

  it("colours open red and fix_verified amber", () => {
    expect(edgeVisualFor("violates").stroke).toBe(colors.accent.error);
    expect(edgeVisualFor("violates", false, "fix_verified").stroke).toBe(colors.accent.warning);
  });

  it("aspect overview counts every violates link, bundled and coloured by state", () => {
    const all = [
      el("REQ-1", { aspect: "requirements" }),
      el("BUG-1", { aspect: "defects", relationships: { violates: [{ role: "r", target: "REQ-1" }] } }),
      el("BUG-2", { aspect: "defects", relationships: { violates: [{ role: "r", target: "REQ-1", state: "fix_verified" }] } }),
      el("BUG-3", { aspect: "defects", relationships: { violates: [{ role: "r", target: "REQ-1", state: "fix_verified" }] } }),
    ];
    const edges = buildAspectOverview(all, buildGraph(all), { aspect: null, parent: null }).edges.filter(
      (e) => e.relType === "violates",
    );
    expect(edges.map((e) => [e.state ?? "open", e.count]).sort()).toEqual([["fix_verified", 2], ["open", 1]]);
    expect(overviewEdgeStroke(edges.find((e) => !e.state)!)).toBe("var(--error)");
    expect(overviewEdgeStroke(edges.find((e) => e.state === "fix_verified")!)).toBe("var(--warning)");
  });
});
