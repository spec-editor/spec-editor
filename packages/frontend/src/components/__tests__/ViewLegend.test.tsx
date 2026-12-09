// @vitest-environment jsdom
/**
 * @implements REQ-056
 *
 * The legend renders inside its view's area, without hover, and only for the
 * notations present in the data currently displayed.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ViewLegend } from "../ViewLegend";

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

function render(activeKeys: string[]) {
  act(() => {
    root.render(<ViewLegend view="traceMap" activeKeys={activeKeys} />);
  });
}

describe("ViewLegend", () => {
  it("renders one item per notation in use, in config order", () => {
    render(["edge:implements", "health:ok"]);
    const items = [...container.querySelectorAll(".view-legend-item")].map((el) =>
      el.getAttribute("data-legend-key"),
    );
    expect(items).toEqual(["health:ok", "edge:implements"]);
  });

  it("explains each notation with a visible label, not a tooltip", () => {
    render(["health:hole"]);
    const item = container.querySelector(".view-legend-item");
    expect(item?.getAttribute("title")).toBeNull();
    expect(item?.textContent).toContain("No implementation or tests");
  });

  it("recomputes when the displayed data set changes", () => {
    render(["health:ok", "health:bug"]);
    expect(container.querySelectorAll(".view-legend-item")).toHaveLength(2);
    render(["health:ok"]);
    expect(container.querySelectorAll(".view-legend-item")).toHaveLength(1);
  });

  it("renders nothing when the view has no data on screen", () => {
    render([]);
    expect(container.querySelector(".view-legend")).toBeNull();
  });
});
