// @vitest-environment jsdom
/** @implements CON-123, CON-124 — AxisMatrix stroke path arrows and the hover/focus frame. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createRoot } from "react-dom/client";
import { act } from "react";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/shell/ownerInboxSelector", () => ({ useOwnerInboxItems: () => ({ activeCount: undefined }) }));

import { AxisMatrix } from "../AxisMatrix";
import { registerSection } from "@/shell/registry";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mount = async (value = "diagram", onChange: (mode: string) => void = () => {}) => {
  registerSection({
    id: "spec",
    label: "Spec",
    order: 0,
    views: [
      { id: "diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" },
      { id: "trace", label: "Trace", tip: "t", component: () => null, timeAxis: "run", mediaAxis: "text" },
      { id: "graph", label: "Graph", tip: "g", component: () => null, timeAxis: "run", mediaAxis: "image" },
    ],
  } as never);
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () =>
    root.render(<AxisMatrix value={value as never} onChange={onChange as never} onOpenInbox={() => {}} />),
  );
  return container;
};

const cell = (c: HTMLElement, column: number, id: string) =>
  c.querySelector<HTMLElement>(`[data-axis-column="${column}"][data-axis-id="${id}"]`)!;

// the pointer "is over" whichever element is assigned here
let under: Element | null = null;
(document as { elementFromPoint: unknown }).elementFromPoint = () => under;

const fire = async (target: EventTarget, type: string) =>
  act(async () => {
    target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, clientX: 1, clientY: 1 }));
  });
const arrows = (c: HTMLElement) => c.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]').length;

// Distinct cell boxes: the column sets x, the position among its siblings sets y.
const zeroRect = Element.prototype.getBoundingClientRect;
Element.prototype.getBoundingClientRect = function (this: HTMLElement) {
  const column = Number(this.dataset?.axisColumn);
  if (!column) return zeroRect.call(this);
  const row = Array.from(this.parentElement!.children).indexOf(this);
  return { left: column * 100, right: column * 100 + 80, top: row * 40, bottom: row * 40 + 30 } as DOMRect;
};
/** Each arrow as [x1, y1, x2, y2]. */
const lines = (c: HTMLElement) =>
  Array.from(c.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]'))
    .map((p) => p.getAttribute("d")!.match(/-?[\d.]+/g)!.map(Number));
const inside = (x: number, y: number, el: Element) => {
  const r = el.getBoundingClientRect();
  return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
};

describe("axis-matrix press twice clears old arrows", () => {
  it("a new press starts from an empty arrow layer", async () => {
    const c = await mount();
    under = cell(c, 1, "design");
    await fire(under, "pointerdown");
    under = cell(c, 2, "text");
    await fire(window, "pointermove");
    await fire(window, "pointerup");
    expect(arrows(c)).toBe(1); // release over a cell keeps the path arrow (CON-123)
    under = cell(c, 1, "run");
    await fire(under, "pointerdown");
    expect(arrows(c)).toBeGreaterThan(0);
    for (const [x, y] of lines(c)) {
      expect(inside(x, y, cell(c, 1, "run"))).toBe(true);
      expect(inside(x, y, cell(c, 1, "design"))).toBe(false);
    }
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
  });
});

describe("axis-matrix release on column 2 drops hint arrows", () => {
  it("only the path arrow from the column-1 cell to the column-2 cell stays", async () => {
    const c = await mount();
    under = cell(c, 1, "run");
    await fire(under, "pointerdown");
    under = cell(c, 2, "text");
    await fire(window, "pointermove");
    const toColumn3 = (c: HTMLElement) =>
      lines(c).filter(([, , x, y]) => Array.from(c.querySelectorAll('[data-axis-column="3"]')).some((el) => inside(x, y, el)));
    expect(toColumn3(c).length).toBeGreaterThan(0); // hints while held (CON-077)
    await fire(window, "pointerup");
    expect(toColumn3(c)).toHaveLength(0);
    const [path, ...rest] = lines(c);
    expect(rest).toHaveLength(0);
    expect(inside(path[0], path[1], cell(c, 1, "run"))).toBe(true);
    expect(inside(path[2], path[3], cell(c, 2, "text"))).toBe(true);
  });
});

describe("axis-matrix stroke path arrows", () => {
  it("drawing a path adds an arrow per passed column; release outside a cell and Escape remove them", async () => {
    const c = await mount();
    under = cell(c, 1, "run");
    await fire(under, "pointerdown");
    const first = arrows(c);
    under = cell(c, 2, "text");
    await fire(window, "pointermove");
    expect(arrows(c)).toBeGreaterThan(0);
    expect(c.querySelector('[data-axis-column="3"]')).not.toBeNull();
    expect(first).toBeGreaterThan(0);
    under = null;
    await fire(window, "pointerup");
    expect(arrows(c)).toBe(0);

    under = cell(c, 1, "run");
    await fire(under, "pointerdown");
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(arrows(c)).toBe(0);
  });
});

/** @implements CON-079 — a press on a media cell rebuilds column 3 before any pointer move. */
describe("axis-matrix media press rebuilds views", () => {
  it("pointer down on an unselected media cell shows its views and aims every arrow at them", async () => {
    const onChange = vi.fn();
    const c = await mount("trace", onChange);
    expect(cell(c, 3, "trace")).not.toBeNull(); // (run, text) is selected
    expect(cell(c, 3, "graph")).toBeNull();
    under = cell(c, 2, "image");
    await fire(under, "pointerdown"); // no pointer move follows
    const held = cell(c, 2, "image");
    const views = Array.from(c.querySelectorAll<HTMLElement>('[data-axis-column="3"]'));
    expect(views.map((el) => el.dataset.axisId)).toEqual(["graph"]); // exactly the views of (run, image)
    expect(lines(c).length).toBeGreaterThan(0);
    for (const [x1, y1, x2, y2] of lines(c)) {
      expect(inside(x1, y1, held)).toBe(true);
      expect(views.some((el) => inside(x2, y2, el))).toBe(true);
    }
    expect(onChange).not.toHaveBeenCalled(); // a press previews, it never navigates
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
  });
});

describe("axis-matrix media press release and cancel", () => {
  it("release on the held cell commits as before; Escape and a release outside restore the columns", async () => {
    const onChange = vi.fn();
    const c = await mount("trace", onChange);

    // release on the held media cell without movement: the click commits the pair's view
    under = cell(c, 2, "image");
    await fire(under, "pointerdown");
    await fire(window, "pointerup");
    await fire(cell(c, 2, "image"), "click");
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("graph");
    expect(cell(c, 3, "trace")).not.toBeNull(); // the selected view's columns are back
    expect(cell(c, 3, "graph")).toBeNull();

    // Escape restores the columns of the selected view, with no commit
    onChange.mockClear();
    under = cell(c, 2, "image");
    await fire(under, "pointerdown");
    expect(cell(c, 3, "graph")).not.toBeNull();
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(cell(c, 3, "trace")).not.toBeNull();
    expect(cell(c, 3, "graph")).toBeNull();
    expect(arrows(c)).toBe(0);

    // a release outside any cell does the same
    under = cell(c, 2, "image");
    await fire(under, "pointerdown");
    expect(cell(c, 3, "graph")).not.toBeNull();
    under = null;
    await fire(window, "pointerup");
    expect(cell(c, 3, "trace")).not.toBeNull();
    expect(cell(c, 3, "graph")).toBeNull();
    expect(arrows(c)).toBe(0);

    // pointercancel does the same
    under = cell(c, 2, "image");
    await fire(under, "pointerdown");
    expect(cell(c, 3, "graph")).not.toBeNull();
    await fire(window, "pointercancel");
    expect(cell(c, 3, "trace")).not.toBeNull();
    expect(cell(c, 3, "graph")).toBeNull();
    expect(arrows(c)).toBe(0);

    // and so does a move past the stroke threshold followed by a release outside any cell
    under = cell(c, 2, "image");
    await fire(under, "pointerdown");
    expect(cell(c, 3, "graph")).not.toBeNull();
    under = null;
    await act(async () => {
      window.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, cancelable: true, clientX: 60, clientY: 60 }));
    });
    await fire(window, "pointerup");
    expect(cell(c, 3, "trace")).not.toBeNull();
    expect(cell(c, 3, "graph")).toBeNull();
    expect(arrows(c)).toBe(0);
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("axis-matrix hover frame", () => {
  it("hover and focus-visible draw the accent frame on any tile with a light background", () => {
    const css = readFileSync(resolve(process.cwd(), "src/styles/globals.css"), "utf8");
    expect(css).toMatch(
      /\.axis-switcher \.section-tab:not\(:disabled\):hover,\s*\.axis-switcher \.section-tab:not\(:disabled\):focus-visible\s*\{\s*border-color: var\(--accent\);/,
    );
    expect(css).toMatch(/\.axis-switcher \.section-tab:not\(:disabled\):hover,\s*\n?\.axis-switcher-path:hover \.axis-chip \{ background: var\(--header-btn-hover\)/);
  });
});
