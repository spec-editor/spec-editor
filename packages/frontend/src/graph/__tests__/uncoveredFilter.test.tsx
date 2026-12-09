// @vitest-environment jsdom
/**
 * @implements CON-125
 *
 * The Trace map «Uncovered» toggle keeps exactly the coverage report's
 * uncovered set and shows its size on the toggle; graph health plays no part.
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { applyFilters } from "../filters";
import type { GraphModel, GraphNodeData as GraphNode } from "../types";
import { GraphToolbar } from "@/components/graph/GraphToolbar";
import { uiText } from "@/config/uiPresentation";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** A node whose `health` getter records every read. */
function node(id: string, health: GraphNode["health"], reads: string[]): GraphNode {
  const n = { id, title: id, aspect: "x", element_type: "req", status: "draft", degree: 0 } as GraphNode;
  Object.defineProperty(n, "health", {
    enumerable: true,
    get: () => {
      reads.push(id);
      return health;
    },
  });
  return n;
}

describe("trace map uncovered filter", () => {
  it("trace map uncovered filter uses coverage set", () => {
    const healthReads: string[] = [];
    const model: GraphModel = {
      nodes: [
        node("A", "ok", healthReads),
        node("B", "violated", healthReads),
        node("C", "ok", healthReads),
        node("D", "bug", healthReads),
        node("E", "ok", healthReads),
      ],
      edges: [
        { id: "e1", source: "A", target: "B", relType: "implements" },
        { id: "e2", source: "B", target: "C", relType: "tested_by" },
      ],
      dangling: [],
    };
    // The coverage report's uncovered set: none of these nodes has health hole.
    const uncovered = new Set(["B", "D"]);

    const result = applyFilters(model, { onlyUncovered: uncovered });
    expect(result.nodes.map((n) => n.id)).toEqual(["B", "D"]);
    expect(result.edges).toHaveLength(0);

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    act(() => {
      root.render(
        <GraphToolbar
          availableAspects={["x"]}
          selectedAspects={new Set(["x"])}
          onToggleAspect={() => {}}
          availableRelTypes={["implements"]}
          selectedRelTypes={new Set(["implements"])}
          onToggleRelType={() => {}}
          search=""
          onSearchChange={() => {}}
          onlyUnhealthy={false}
          onToggleOnlyUnhealthy={() => {}}
          onlyUncovered
          uncoveredCount={uncovered.size}
          onToggleOnlyUncovered={() => {}}
          hasSelection={false}
          neighborhoodDepth={null}
          onNeighborhoodDepthChange={() => {}}
          onFit={() => {}}
          nodeCount={result.nodes.length}
          edgeCount={result.edges.length}
        />,
      );
    });
    const toggle = container.querySelector<HTMLButtonElement>(
      `button[data-tip="${uiText("graphOnlyUncoveredTip")}"]`,
    );
    expect(toggle?.textContent).toBe("Uncovered 2");
    expect(toggle?.textContent?.toLowerCase()).not.toContain("hole");
    act(() => root.unmount());
    container.remove();

    expect(healthReads).toEqual([]);
  });
});
