// @vitest-environment jsdom
/**
 * @implements REQ-055
 *
 * The graph toolbar takes every caption, tooltip and counter from the
 * presentation config's single interface language, so the Trace map screen
 * cannot mix languages between its toolbar and its legend/start-budget bar.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { GraphToolbar } from "../GraphToolbar";
import { uiText } from "@/config/uiPresentation";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
});

function render(availableAspects = ["non_functional"]) {
  act(() => {
    root.render(
      <GraphToolbar
        availableAspects={availableAspects}
        selectedAspects={new Set(["non_functional"])}
        onToggleAspect={() => {}}
        availableRelTypes={["implements"]}
        selectedRelTypes={new Set(["implements"])}
        onToggleRelType={() => {}}
        search=""
        onSearchChange={() => {}}
        onlyUnhealthy={false}
        onToggleOnlyUnhealthy={() => {}}
        onlyUncovered={false}
        uncoveredCount={0}
        onToggleOnlyUncovered={() => {}}
        hasSelection
        neighborhoodDepth={null}
        onNeighborhoodDepthChange={() => {}}
        onFit={() => {}}
        nodeCount={12}
        edgeCount={7}
      />,
    );
  });
}

describe("GraphToolbar labels", () => {
  /** @implements WID-086 */
  it("aspect label user interface uses its display name on the aspect chip", () => {
    render(["user_interface", "custom_aspect"]);
    const chips = container.querySelectorAll(".graph-toolbar-chips button");
    expect(chips[0].textContent).toBe("🖥️ User Interface");
    expect(chips[1].textContent).toBe("custom aspect");
  });

  it("labels its controls from the presentation config", () => {
    render();
    const text = container.textContent ?? "";
    for (const key of [
      "graphAspects",
      "graphRelations",
      "graphOnlyUnhealthy",
      "graphOnlyUncovered",
      "graphNeighborhood",
      "graphNeighborhoodOff",
      "graphFit",
    ]) {
      expect(text).toContain(uiText(key));
    }
    expect(container.querySelector<HTMLInputElement>(".graph-toolbar-search")?.placeholder).toBe(
      uiText("graphSearchPlaceholder"),
    );
  });

  it("renders the node/edge counter from the config template", () => {
    render();
    expect(container.querySelector(".graph-toolbar-counts")?.textContent).toBe(
      uiText("graphCounts", { nodes: 12, edges: 7 }),
    );
  });

  it("keeps no hard-coded caption in the toolbar's own text", () => {
    render();
    // Chips show aspect display names and relation ids; all other text is
    // a config label.
    const allowed = new Set([
      ...[
        "graphAspects",
        "graphRelations",
        "graphOnlyUnhealthy",
        "graphOnlyUncovered",
        "graphNeighborhood",
        "graphNeighborhoodOff",
        "graphFit",
      ].map((key) => uiText(key)),
      uiText("graphCounts", { nodes: 12, edges: 7 }),
      `${uiText("graphOnlyUncovered")} 0`,
    ]);
    for (const option of container.querySelectorAll("option")) {
      if (option.value) allowed.add(uiText("graphNeighborhoodHops", { hops: Number(option.value) }));
    }
    for (const el of container.querySelectorAll("*")) {
      if (el.closest(".graph-toolbar-chips")) continue;
      const own = [...el.childNodes]
        .filter((n) => n.nodeType === Node.TEXT_NODE)
        .map((n) => n.textContent?.trim())
        .filter(Boolean)
        .join(" ");
      if (own) expect(allowed).toContain(own);
    }
  });
});
