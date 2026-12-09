// @vitest-environment jsdom
/**
 * WID-060 — the coverage heat map renders one row per aspect, colors each
 * cell on a red->green scale (at least four discrete steps) while always
 * printing the percentage in the cell, and renders an aspect with no
 * elements as a grey dash instead of an error. It also carries a
 * `data-tip` tooltip (aspect, covered/total, elements without relations)
 * and, when `onAspectClick` is passed, becomes a click/Enter/Space entry
 * point into the requirements tree — except for an empty (grey) cell,
 * which stays inert either way.
 *
 * @implements WID-060
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CoverageHeatMap } from "../CoverageHeatMap";
import type { AspectCoverage } from "@/mcp/useMetrics";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => {
    root?.unmount();
  });
  container.remove();
});

function render(aspects: AspectCoverage[], onAspectClick?: (aspectId: string) => void) {
  act(() => {
    root = createRoot(container);
    root.render(<CoverageHeatMap aspects={aspects} onAspectClick={onAspectClick} />);
  });
}

const ASPECTS: AspectCoverage[] = [
  {
    aspect_id: "modules",
    aspect_name: "Modules",
    total_elements: 10,
    covered_elements: 10,
    uncovered_count: 0,
    coverage_ratio: 1.0,
  },
  {
    aspect_id: "user_scenarios",
    aspect_name: "User Scenarios",
    total_elements: 10,
    covered_elements: 3,
    uncovered_count: 7,
    coverage_ratio: 0.3,
  },
  {
    aspect_id: "nfr",
    aspect_name: "Non-Functional",
    total_elements: 0,
    covered_elements: 0,
    uncovered_count: 0,
    coverage_ratio: null,
  },
];

describe("CoverageHeatMap (WID-060)", () => {
  it("renders one row per aspect with its percentage as text in the cell", () => {
    render(ASPECTS);
    expect(container.textContent).toContain("Modules");
    expect(container.textContent).toContain("100%");
    expect(container.textContent).toContain("User Scenarios");
    expect(container.textContent).toContain("30%");
  });

  it("uses at least four distinct colors across the coverage range", () => {
    const spread: AspectCoverage[] = [0, 0.25, 0.5, 0.75, 1].map((ratio, i) => ({
      aspect_id: `a${i}`,
      aspect_name: `Aspect ${i}`,
      total_elements: 10,
      covered_elements: Math.round(ratio * 10),
      uncovered_count: 10 - Math.round(ratio * 10),
      coverage_ratio: ratio,
    }));
    render(spread);
    const cells = Array.from(container.querySelectorAll("[data-tip]")) as HTMLElement[];
    const distinctColors = new Set(cells.map((c) => c.style.background));
    expect(distinctColors.size).toBeGreaterThanOrEqual(4);
  });

  it("renders an aspect with no elements as a grey cell with a dash, not an error", () => {
    render(ASPECTS);
    const cells = Array.from(container.querySelectorAll("[data-tip]")) as HTMLElement[];
    const emptyCell = cells.find((c) => c.textContent === "—");
    expect(emptyCell).toBeTruthy();
    expect(emptyCell?.style.background).toBe("var(--heat-empty)");
  });

  it("returns null with no aspects instead of rendering an empty grid", () => {
    render([]);
    expect(container.querySelector('[data-spec-id="WID-060"]')).toBeNull();
  });

  it("tooltips a covered cell with aspect, covered/total and the unlinked count", () => {
    render(ASPECTS);
    const cell = container.querySelector(
      '[data-testid="coverage-cell-user_scenarios"]',
    ) as HTMLElement;
    expect(cell.getAttribute("data-tip")).toBe(
      "User Scenarios: 3/10 covered, 7 without links — click to open the tree filtered to them.",
    );
  });

  it("clicking a covered cell calls onAspectClick with that aspect's id", () => {
    const onAspectClick = vi.fn();
    render(ASPECTS, onAspectClick);
    const cell = container.querySelector(
      '[data-testid="coverage-cell-user_scenarios"]',
    ) as HTMLElement;
    expect(cell.getAttribute("role")).toBe("button");
    act(() => {
      cell.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onAspectClick).toHaveBeenCalledWith("user_scenarios");
  });

  it("also activates a covered cell on Enter/Space (keyboard nav)", () => {
    const onAspectClick = vi.fn();
    render(ASPECTS, onAspectClick);
    const cell = container.querySelector(
      '[data-testid="coverage-cell-user_scenarios"]',
    ) as HTMLElement;
    act(() => {
      cell.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    expect(onAspectClick).toHaveBeenCalledWith("user_scenarios");
  });

  it("disables click/keyboard navigation on an empty (grey) cell even with onAspectClick set", () => {
    const onAspectClick = vi.fn();
    render(ASPECTS, onAspectClick);
    const emptyCell = container.querySelector(
      '[data-testid="coverage-cell-nfr"]',
    ) as HTMLElement;
    expect(emptyCell.getAttribute("role")).toBeNull();
    expect(emptyCell.getAttribute("tabIndex")).toBeNull();
    act(() => {
      emptyCell.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onAspectClick).not.toHaveBeenCalled();
  });
});
