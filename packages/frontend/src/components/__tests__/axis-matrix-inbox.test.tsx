// @vitest-environment jsdom
/** @implements CON-103, CON-104, CON-105 — Inbox tile of the AxisMatrix: count and keyboard. */
import { createRoot as createReactRoot } from "react-dom/client";
import { act, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

let activeCount: number | undefined = 2;
vi.mock("@/shell/ownerInboxSelector", () => ({ useOwnerInboxItems: () => ({ activeCount }) }));

import { AxisMatrix } from "../AxisMatrix";
import { getRegisteredSections, registerSection } from "@/shell/registry";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const roots: ReturnType<typeof createReactRoot>[] = [];
const createRoot: typeof createReactRoot = (...args) => {
  const root = createReactRoot(...args);
  roots.push(root);
  return root;
};

afterEach(async () => {
  await act(async () => roots.splice(0).forEach((root) => root.unmount()));
  for (const section of getRegisteredSections()) registerSection({ ...section, views: [] });
  document.body.replaceChildren();
  activeCount = 2;
});

const mount = async (onOpenInbox: () => void) => {
  registerSection({
    id: "matrix-test-spec",
    label: "Spec",
    order: 0,
    views: [{ id: "matrix-test-diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" }],
  } as never);
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
    await act(async () => root.render(<AxisMatrix value="matrix-test-diagram" onChange={() => {}} onOpenInbox={onOpenInbox} />));
  return container;
};

describe("axis-matrix inbox tile keyboard", () => {
  it("retains registered view labels in matrix slots", async () => {
    const c = await mount(() => {});
    const view = c.querySelector('[data-testid="axis-view-matrix-test-diagram"]');
    expect(view?.textContent).toBe("Diagram");
    expect(view?.getAttribute("data-tip")).toBe("Diagram");
  });

  it("provides named tablists with valid tab ancestry for all columns and Inbox", async () => {
    const c = await mount(() => {});
    const lists = Array.from(c.querySelectorAll<HTMLElement>('[role="tablist"]'));
    expect(lists.map((list) => list.getAttribute("aria-label"))).toEqual(["Inbox", "Time axis", "Media axis", "View"]);
    for (const list of lists) {
      expect(list.querySelectorAll('[role="tab"]')).not.toHaveLength(0);
      expect(list.querySelectorAll('[role="tab"]:not([aria-selected])')).toHaveLength(0);
    }
    for (const tab of Array.from(c.querySelectorAll('[role="tab"]'))) {
      expect(tab.closest('[role="tablist"]')).not.toBeNull();
    }
  });

  it("arrow keys reach the Inbox tile; Enter and Space open the inbox; count shown only above zero", async () => {
    const open = vi.fn();
    const c = await mount(open);
    const tile = c.querySelector<HTMLButtonElement>('[data-testid="axis-inbox-tile"]')!;
    expect(tile.querySelector('[data-testid="axis-inbox-count"]')?.textContent).toBe("2");
    expect(tile.querySelector('[data-spec-id="WID-048"]')).not.toBeNull();
    expect(tile.dataset.axisColumn).toBeUndefined();

    const cells = Array.from(c.querySelectorAll<HTMLButtonElement>('[data-axis-cell="1"]'));
    expect(cells[0]).toBe(tile);
    const selected = cells.find((b) => b.getAttribute("aria-selected") === "true")!;
    selected.focus();
    await act(async () => {
      selected.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    });
    expect(document.activeElement).toBe(tile);

    await act(async () => {
      tile.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    expect(open).toHaveBeenCalledTimes(1);
    await act(async () => {
      tile.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true }));
    });
    expect(open).toHaveBeenCalledTimes(2);

    activeCount = 0;
    const c0 = await mount(open);
    expect(c0.querySelector('[data-testid="axis-inbox-count"]')).toBeNull();
    expect(c0.querySelector('[data-testid="axis-inbox-tile"]')).not.toBeNull();
  });
});

describe("CON-114 inbox tile state", () => {
  it("inbox tile active and axes restored", async () => {
    activeCount = 1;
    registerSection({
      id: "matrix-state-spec",
      label: "Spec",
      order: 0,
      views: [
        { id: "diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "matrix-state-run-text", label: "Run text", tip: "r", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 5,
      views: [{ id: "inbox", label: "Inbox", tip: "i", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    await act(async () => root.render(<AxisMatrix value="inbox" onChange={() => {}} onOpenInbox={() => {}} />));
    const tile = c.querySelector('[data-testid="axis-inbox-tile"]')!;
    expect(tile.getAttribute("aria-selected")).toBe("true");
    expect(c.querySelector('[data-testid="axis-time-design"]')?.getAttribute("aria-selected")).toBe("false");
    expect(c.querySelector('[data-testid="axis-time-run"]')?.getAttribute("aria-selected")).toBe("false");
    expect(c.querySelector('[data-testid="axis-media-text"]')?.getAttribute("aria-selected")).toBe("true");
    expect(c.querySelectorAll('[data-axis-cell="2"][aria-selected="true"]')).toHaveLength(1);
    expect(c.querySelectorAll('[data-axis-cell="3"][aria-selected="true"]')).toHaveLength(0);
    expect(c.querySelectorAll('[data-axis-cell="3"]:not(:disabled)')).toHaveLength(0);
    expect(c.querySelector('[data-testid="axis-view-inbox"]')).toBeNull();
    await act(async () => root.render(<AxisMatrix value="diagram" onChange={() => {}} onOpenInbox={() => {}} />));
    expect(c.querySelector('[data-testid="axis-inbox-tile"]')!.getAttribute("aria-selected")).toBe("false");
  });
  it("shell has exactly one Inbox control", async () => {
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    await act(async () => root.render(<AxisMatrix value="inbox" onChange={() => {}} onOpenInbox={() => {}} />));
    const labelled = Array.from(c.querySelectorAll("button")).filter((b) => b.textContent?.trim().startsWith("Inbox"));
    expect(labelled).toHaveLength(1);
  });
});

describe("CON-104 inbox tile regression", () => {
  const setup = async () => {
    activeCount = 1;
    registerSection({
      id: "delivery-run-text-test",
      label: "Spec",
      order: 0,
      views: [
        { id: "matrix-test-diagram", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "runlog", label: "Run log", tip: "r", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 5,
      views: [{ id: "inbox", label: "Inbox", tip: "i", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    const Harness = () => {
    const [value, setValue] = useState("run-text-design-test");
      return <AxisMatrix value={value} onChange={setValue} onOpenInbox={() => setValue("inbox")} />;
    };
    await act(async () => root.render(<Harness />));
    return c;
  };

  it("arrow keys rove over Inbox, Design and Run in column 1", async () => {
    const c = await setup();
    const tile = c.querySelector<HTMLButtonElement>('[data-testid="axis-inbox-tile"]')!;
    const design = c.querySelector<HTMLButtonElement>('[data-testid="axis-time-design"]')!;
    const run = c.querySelector<HTMLButtonElement>('[data-testid="axis-time-run"]')!;
    expect(Array.from(c.querySelectorAll('[data-axis-cell="1"]'))).toEqual([tile, design, run]);
    const press = async (el: HTMLElement, key: string) =>
      act(async () => {
        el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
      });
    tile.focus();
    await press(tile, "ArrowDown");
    expect(document.activeElement).toBe(design);
    await press(design, "ArrowDown");
    expect(document.activeElement).toBe(run);
    await press(run, "ArrowDown");
    expect(document.activeElement).toBe(tile);
  });

  it("a click selects only the Inbox tile and TEXT", async () => {
    const c = await setup();
    await act(async () => c.querySelector<HTMLButtonElement>('[data-testid="axis-inbox-tile"]')!.click());
    const selected = Array.from(c.querySelectorAll('[aria-selected="true"]')).map((e) => e.getAttribute("data-testid"));
    expect(selected.sort()).toEqual(["axis-inbox-tile", "axis-media-text"]);
  });

  it("Run then Text selects the run text log when Inbox shares that axis", async () => {
    activeCount = 1;
    registerSection({
      id: "delivery-run-text-test",
      label: "Delivery",
      order: 1,
      views: [
        { id: "delivery-run-text-design", label: "Diagram", tip: "d", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "run-log", label: "Log", tip: "l", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 5,
      views: [{ id: "inbox", label: "Inbox", tip: "i", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    const Harness = () => {
      const [value, setValue] = useState("delivery-run-text-design");
      return <AxisMatrix value={value} onChange={setValue} onOpenInbox={() => setValue("inbox")} />;
    };
    await act(async () => root.render(<Harness />));
    await act(async () => c.querySelector<HTMLButtonElement>('[data-testid="axis-time-run"]')!.click());
    await act(async () => c.querySelector<HTMLButtonElement>('[data-testid="axis-media-text"]')!.click());
    expect(c.querySelector('[data-testid="axis-view-run-log"]')?.getAttribute("aria-selected")).toBe("true");
    expect(c.querySelector('[data-testid="axis-view-inbox"]')).toBeNull();
  });
});

/** @implements CON-134 @implements CON-069 @implements WID-012 */
describe("axis-matrix hides unavailable cells", () => {
  const setup = async (initialValue = "hide-graph") => {
    registerSection({
      id: "hide-spec",
      label: "Spec",
      order: 0,
      views: [
        { id: "hide-text", label: "Text", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "hide-graph", label: "Graph", component: () => null, timeAxis: "design", mediaAxis: "image" },
        { id: "hide-dyn", label: "Dynamic", component: () => null, timeAxis: "design", mediaAxis: "dynamic" },
        { id: "hide-run", label: "Run text", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 5,
      views: [{ id: "inbox", label: "Inbox", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    const changed = vi.fn();
    const Harness = () => {
      const [value, setValue] = useState(initialValue);
      return <AxisMatrix value={value} onChange={(next) => { changed(next); setValue(next); }} onOpenInbox={() => setValue("inbox")} />;
    };
    await act(async () => root.render(<Harness />));
    const q = (id: string) => c.querySelector<HTMLButtonElement>(`[data-testid="axis-${id}"]`);
    const click = async (id: string) => act(async () => q(id)!.click());
    const key = async (id: string, key: string) => act(async () => {
      q(id)!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
    });
    return { c, q, click, key, changed };
  };

  it("with Inbox chosen, Graph and Dynamic are absent and TEXT is selected", async () => {
    const m = await setup();
    expect(m.q("media-image")?.getAttribute("aria-selected")).toBe("true");
    expect(m.q("media-dynamic")).not.toBeNull();
    await m.click("inbox-tile");
    expect(m.q("media-image")).toBeNull();
    expect(m.q("media-dynamic")).toBeNull();
    expect(m.q("media-text")?.getAttribute("aria-selected")).toBe("true");
    expect(m.q("media-text")?.classList.contains("active")).toBe(true);
    expect(m.q("media-text")?.tabIndex).toBe(0);
    expect(m.c.querySelectorAll('[aria-selected="true"]')).toHaveLength(2);
    // CON-071: unused column-3 slots draw no tile but keep their place.
    expect(m.c.querySelectorAll('[data-axis-cell="3"]')).toHaveLength(0);
    expect(m.c.querySelectorAll('[data-testid="axis-switcher-view"] [data-axis-hidden^="slot-"]').length).toBeGreaterThanOrEqual(3);

    m.q("inbox-tile")!.focus();
    await m.key("inbox-tile", "Tab");
    expect(document.activeElement).toBe(m.q("media-text"));
    for (const key of ["ArrowDown", "ArrowUp", "w", "e", "Enter"]) {
      await m.key("media-text", key);
      expect(document.activeElement).toBe(m.q("media-text"));
    }
    expect(m.changed).not.toHaveBeenCalled();
    expect(m.q("inbox-tile")?.getAttribute("aria-selected")).toBe("true");
  });

  it("selecting a time with one media and view selects both and restores choices on leaving", async () => {
    const m = await setup();
    await m.click("time-run");
    expect(m.q("media-image")).toBeNull();
    expect(m.q("media-dynamic")).toBeNull();
    expect(m.q("media-text")?.getAttribute("aria-selected")).toBe("true");
    expect(m.q("view-hide-run")?.getAttribute("aria-selected")).toBe("true");
    expect(m.changed).toHaveBeenCalledExactlyOnceWith("hide-run");
    await m.click("time-design");
    expect(m.q("media-image")).not.toBeNull();
    expect(m.q("media-dynamic")).not.toBeNull();
  });

  it("stroke previews skip unavailable media without committing the sole choice", async () => {
    const m = await setup();
    let under: Element | null = m.q("time-run");
    const hitTest = Object.getOwnPropertyDescriptor(document, "elementFromPoint");
    Object.defineProperty(document, "elementFromPoint", { configurable: true, value: () => under });
    try {
      await act(async () => m.q("time-run")!.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 })));
      expect(m.q("media-image")).toBeNull();
      expect(m.q("media-dynamic")).toBeNull();
      expect(m.q("media-text")?.getAttribute("aria-selected")).toBe("true");
      under = m.q("media-text");
      await act(async () => window.dispatchEvent(new MouseEvent("pointermove", { clientX: 40, clientY: 1 })));
      expect(m.q("view-hide-run")).not.toBeNull();
      expect(m.changed).not.toHaveBeenCalled();
      await act(async () => window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
      expect(m.q("media-image")?.getAttribute("aria-selected")).toBe("true");
      expect(m.q("media-dynamic")).not.toBeNull();
      expect(m.changed).not.toHaveBeenCalled();

      under = m.q("time-run");
      await act(async () => under!.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 })));
      await act(async () => window.dispatchEvent(new MouseEvent("pointermove", { clientX: 1, clientY: 40 })));
      await act(async () => window.dispatchEvent(new MouseEvent("pointerup", { clientX: 1, clientY: 40 })));
      expect(m.changed).toHaveBeenCalledExactlyOnceWith("hide-run");
      expect(m.q("view-hide-run")?.getAttribute("aria-selected")).toBe("true");
    } finally {
      if (hitTest) Object.defineProperty(document, "elementFromPoint", hitTest);
      else Reflect.deleteProperty(document, "elementFromPoint");
    }
  });

  it("auto-selects the sole media and view when catalog choices change", async () => {
    const m = await setup();
    await act(async () => registerSection({
      id: "hide-spec", label: "Spec", order: 0,
      views: [{ id: "hide-only", label: "Only", component: () => null, timeAxis: "design", mediaAxis: "dynamic" }],
    } as never));
    expect(m.q("media-text")).toBeNull();
    expect(m.q("media-image")).toBeNull();
    expect(m.q("media-dynamic")?.getAttribute("aria-selected")).toBe("true");
    expect(m.q("view-hide-only")?.getAttribute("aria-selected")).toBe("true");
    expect(m.changed).toHaveBeenCalledExactlyOnceWith("hide-only");
  });
});

/** @implements CON-134 @implements CON-071 @implements WID-012 */
describe("axis-matrix hidden cell keeps place", () => {
  const mountInbox = async () => {
    registerSection({
      id: "place-spec",
      label: "Spec",
      order: 0,
      views: [
        { id: "place-text", label: "Text", component: () => null, timeAxis: "design", mediaAxis: "text" },
        { id: "place-graph", label: "Graph", component: () => null, timeAxis: "design", mediaAxis: "image" },
        { id: "place-dyn", label: "Dynamic", component: () => null, timeAxis: "design", mediaAxis: "dynamic" },
        { id: "place-long", label: "A very long registered view label", component: () => null, timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    registerSection({
      id: "inbox",
      label: "Inbox",
      order: 5,
      views: [{ id: "inbox", label: "Inbox", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never);
    const c = document.createElement("div");
    document.body.appendChild(c);
    const root = createRoot(c);
    const Harness = () => {
      const [value, setValue] = useState("place-graph");
      return <AxisMatrix value={value} onChange={setValue} onOpenInbox={() => setValue("inbox")} />;
    };
    await act(async () => root.render(<Harness />));
    return c;
  };

  it("hidden media cells stay in the grid, invisible, unfocusable and not announced", async () => {
    const c = await mountInbox();
    const slots = () => Array.from(c.querySelectorAll('[data-testid="axis-switcher-media"] > *')).map((e) => e.textContent);
    const before = slots();
    await act(async () => c.querySelector<HTMLButtonElement>('[data-testid="axis-inbox-tile"]')!.click());
    expect(slots()).toEqual(before);
    for (const m of ["image", "dynamic"]) {
      const cell = c.querySelector<HTMLElement>(`[data-axis-hidden="${m}"]`)!;
      expect(cell).not.toBeNull();
      expect(cell.tagName).not.toBe("BUTTON");
      expect(cell.getAttribute("aria-hidden")).toBe("true");
      expect(cell.hasAttribute("tabindex")).toBe(false);
      expect(cell.hasAttribute("role")).toBe(false);
      expect(cell.classList.contains("axis-cell-hidden")).toBe(true);
      expect(c.querySelector(`[data-testid="axis-media-${m}"]`)).toBeNull();
    }
  });

  it("view column keeps sizers for every registered label and fixed empty slots", async () => {
    const c = await mountInbox();
    const view = c.querySelector('[data-testid="axis-switcher-view"]')!;
    const sizers = () => Array.from(view.querySelectorAll(".axis-cell-sizer")).map((e) => e.textContent);
    const slots = () => view.querySelectorAll('[data-axis-hidden^="slot-"]').length;
    const sizersBefore = sizers();
    const slotsBefore = slots();
    expect(sizersBefore).toContain("A very long registered view label");
    expect(sizersBefore).toContain("Graph");
    await act(async () => c.querySelector<HTMLButtonElement>('[data-testid="axis-inbox-tile"]')!.click());
    expect(sizers()).toEqual(sizersBefore);
    expect(view.querySelectorAll('[data-axis-cell="3"]')).toHaveLength(0);
    expect(slots()).toBeGreaterThanOrEqual(slotsBefore);
    for (const empty of Array.from(view.querySelectorAll<HTMLElement>('[data-axis-hidden^="slot-"]'))) {
      expect(empty.textContent).toBe("");
      expect(empty.getAttribute("aria-hidden")).toBe("true");
      expect(empty.hasAttribute("data-axis-cell")).toBe(false);
    }
  });

  it("axis-matrix stable column geometry retains all labels and slots across selections", async () => {
    const c = await mountInbox();
    const columns = () => Array.from(c.querySelectorAll<HTMLElement>('[data-testid="axis-switcher"] > .axis-switcher-group'));
    const layout = () => columns().map((column) => ({
      classes: column.className,
      slots: column.querySelectorAll("[data-axis-cell], [data-axis-hidden]").length,
      sizingLabels: Array.from(column.querySelectorAll(column.classList.contains("axis-switcher-view")
        ? ".axis-cell-sizer"
        : "[data-axis-cell], [data-axis-hidden]",
      )).map((cell) => cell.textContent),
    }));
    const design = layout();
    expect(design.map((column) => column.slots)).toEqual([3, 3, 3]);
    expect(design[0].sizingLabels).toEqual(["Inbox2", "Design", "Run"]);
    expect(design[1].sizingLabels).toEqual(["Text", "Graph", "Dynamic"]);
    expect(design[2].sizingLabels).toContain("A very long registered view label");
    for (const id of ["axis-time-run", "axis-inbox-tile", "axis-time-design"]) {
      await act(async () => c.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!.click());
      expect(layout()).toEqual(design);
    }
  });

  it("reserves all registered view rows while changing pairs and opening Inbox", async () => {
    const c = await mountInbox();
    await act(async () => registerSection({
      id: "place-many", label: "More views", order: 1,
      views: Array.from({ length: 2 }, (_, i) => ({
        id: `place-extra-${i}`, label: `Extra view ${i}`, component: () => null,
        timeAxis: "run", mediaAxis: "text",
      })),
    } as never));
    const slots = () => c.querySelectorAll('[data-testid="axis-switcher-view"] [data-axis-cell="3"], [data-testid="axis-switcher-view"] [data-axis-hidden^="slot-"]');
    expect(slots()).toHaveLength(3);
    for (const id of ["axis-time-run", "axis-inbox-tile", "axis-time-design"]) {
      await act(async () => c.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!.click());
      expect(slots()).toHaveLength(3);
    }
  });

  it("keeps unavailable time labels as inert placeholders", async () => {
    const c = await mountInbox();
    await act(async () => registerSection({
      id: "place-spec", label: "Spec", order: 0,
      views: [{ id: "place-only-run", label: "Run view", component: () => null, timeAxis: "run", mediaAxis: "text" }],
    } as never));
    const placeholder = c.querySelector<HTMLElement>('[data-axis-hidden="design"]')!;
    expect(placeholder.textContent).toBe("Design");
    expect(placeholder.getAttribute("aria-hidden")).toBe("true");
    expect(placeholder.classList.contains("axis-cell-hidden")).toBe(true);
    placeholder.focus();
    expect(document.activeElement).not.toBe(placeholder);
    expect(c.querySelector('[data-testid="axis-time-design"]')).toBeNull();
  });
});
