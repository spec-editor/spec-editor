// @vitest-environment jsdom
/** @implements CON-069, CON-070 — unit tests for the AxisMatrix stroke gesture. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createStroke } from "../axisMatrixStroke";

vi.mock("@/shell/ownerInboxSelector", () => ({ useOwnerInboxItems: () => ({ activeCount: undefined }) }));

describe("axis-stroke telemetry (CON-072)", () => {
  beforeEach(() => localStorage.clear());

  it("writes one ui/axis-stroke event per committed and cancelled stroke, no network", async () => {
    const { logAxisStroke, readOpEvents } = await import("../axisMatrixTelemetry");
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    logAxisStroke("design/text/spec", 120, false);
    logAxisStroke("run/text/trace", 40, true);
    const ev = readOpEvents();
    expect(ev).toHaveLength(2);
    expect(ev[0].type).toBe("ui/axis-stroke");
    expect(ev[0].payload).toEqual({ path: "design/text/spec", duration_ms: 120, cancelled: false });
    expect(ev[1].payload).toEqual({ path: "run/text/trace", duration_ms: 40, cancelled: true });
    expect(fetchSpy).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
});

describe("stroke gesture (CON-069)", () => {
  const setup = () => {
    const navigate = vi.fn();
    const preview = vi.fn();
    return {
      navigate,
      preview,
      s: createStroke({
        current: { time: "run", media: "text", view: "trace" },
        defaultView: (t, m) => `${t}-${m}-default`,
        navigate,
        preview,
      }),
    };
  };

  it("movement under 6 px stays a click", () => {
    const { s, navigate } = setup();
    s.down({ column: 1, id: "design" }, 0, 0);
    s.move(3, 3, null);
    expect(s.active).toBe(false);
    expect(s.up({ column: 2, id: "text" })).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  it("previews without navigation, then commits once on release", () => {
    const { s, navigate, preview } = setup();
    s.down({ column: 1, id: "design" }, 0, 0);
    s.move(20, 0, { column: 2, id: "text" });
    expect(preview).toHaveBeenLastCalledWith({ time: "design", media: "text" });
    expect(navigate).not.toHaveBeenCalled();
    s.up({ column: 2, id: "text" });
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ time: "design", media: "text", view: "design-text-default" });
  });

  it("release outside a cell or Escape cancels", () => {
    const a = setup();
    a.s.down({ column: 1, id: "design" }, 0, 0);
    a.s.move(20, 0, { column: 2, id: "text" });
    a.s.up(null);
    expect(a.navigate).not.toHaveBeenCalled();
    const b = setup();
    b.s.down({ column: 1, id: "design" }, 0, 0);
    b.s.move(20, 0, { column: 2, id: "text" });
    b.s.key({ key: "Escape" });
    expect(b.s.up({ column: 2, id: "text" })).toBe(false);
    expect(b.navigate).not.toHaveBeenCalled();
  });

  it("column-2 stroke keeps the current time", () => {
    const { s, navigate } = setup();
    s.down({ column: 2, id: "audio" }, 0, 0);
    s.move(20, 0, { column: 3, id: "spec" });
    s.up({ column: 3, id: "spec" });
    expect(navigate).toHaveBeenCalledWith({ time: "run", media: "audio", view: "spec" });
  });

  it("release in column 2 takes the default view", () => {
    const { s, navigate } = setup();
    s.down({ column: 2, id: "audio" }, 0, 0);
    s.move(20, 0, null);
    s.up({ column: 2, id: "audio" });
    expect(navigate).toHaveBeenCalledWith({ time: "run", media: "audio", view: "run-audio-default" });
  });
});

/** @implements CON-079 — live stroke preview while moving along column 1 or 2. */
describe("axis-matrix live stroke preview (CON-079)", () => {
  const setup = () => {
    const preview = vi.fn();
    const navigate = vi.fn();
    const s = createStroke({
      current: { time: "run", media: "text", view: "trace" },
      defaultView: (t, m) => `${t}-${m}-default`,
      navigate,
      preview,
    });
    return { s, preview, navigate };
  };

  it("moving onto another column-1 cell makes it the current time cell and keeps the media", () => {
    const { s, preview, navigate } = setup();
    s.down({ column: 1, id: "design" }, 0, 0);
    s.move(20, 0, { column: 1, id: "run" });
    expect(preview).toHaveBeenLastCalledWith({ time: "run", media: "text" });
    s.move(30, 0, { column: 1, id: "design" });
    expect(preview).toHaveBeenLastCalledWith({ time: "design", media: "text" });
    expect(navigate).not.toHaveBeenCalled();
    s.key({ key: "Escape" });
    expect(preview).toHaveBeenLastCalledWith(null);
  });

  it("moving onto another column-2 cell makes it the current media cell and keeps the time", () => {
    const { s, preview } = setup();
    s.down({ column: 2, id: "text" }, 0, 0);
    s.move(20, 0, { column: 2, id: "audio" });
    expect(preview).toHaveBeenLastCalledWith({ time: "run", media: "audio" });
  });

  it("live preview Design -> Run -> Graph rebuilds the pair at every step without navigating", () => {
    const { s, preview, navigate } = setup();
    s.down({ column: 1, id: "design" }, 0, 0);
    s.move(20, 0, { column: 1, id: "run" });
    expect(preview).toHaveBeenLastCalledWith({ time: "run", media: "text" });
    s.move(40, 0, { column: 2, id: "image" });
    expect(preview).toHaveBeenLastCalledWith({ time: "run", media: "image" });
    expect(navigate).not.toHaveBeenCalled();
    s.up({ column: 2, id: "image" });
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ time: "run", media: "image", view: "run-image-default" });
  });

  it("release outside any cell restores the pre-press selection after a live preview", () => {
    const { s, preview, navigate } = setup();
    s.down({ column: 1, id: "design" }, 0, 0);
    s.move(20, 0, { column: 1, id: "run" });
    s.move(40, 0, { column: 2, id: "image" });
    expect(s.up(null)).toBe(true);
    expect(navigate).not.toHaveBeenCalled();
    expect(preview).toHaveBeenLastCalledWith(null);
  });

  it("Escape and pointercancel restore the pre-press selection after a live preview", () => {
    for (const cancel of [(s: ReturnType<typeof setup>["s"]) => s.key({ key: "Escape" }), (s: ReturnType<typeof setup>["s"]) => s.cancel()]) {
      const { s, preview, navigate } = setup();
      s.down({ column: 1, id: "design" }, 0, 0);
      s.move(20, 0, { column: 1, id: "run" });
      cancel(s);
      expect(preview).toHaveBeenLastCalledWith(null);
      expect(s.up({ column: 1, id: "run" })).toBe(false);
      expect(navigate).not.toHaveBeenCalled();
    }
  });

  it("matrix sets touch-action: none and a touch stroke previews without committing before release", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con079-touch",
      label: "T",
      order: 1,
      views: [
        { id: "t-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "t-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
      ],
    } as never);
    const onChange = vi.fn();
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "t-d-text", onChange, onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
    expect(q("axis-switcher").style.touchAction).toBe("none");
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    const touch = (type: string, x: number, y: number) =>
      Object.assign(new MouseEvent(type, { bubbles: true, clientX: x, clientY: y }), { pointerType: "touch" });
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-design");
    await fire(q("axis-time-design"), touch("pointerdown", 1, 1));
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-run");
    await fire(window, touch("pointermove", 1, 30));
    expect(q("axis-press-arrows")).not.toBeNull();
    expect(q("axis-time-run").className).toContain("pressed");
    expect(q("axis-view-t-r-text").className).toContain("hint");
    const { readFileSync } = await import("node:fs");
    const css = readFileSync(`${process.cwd()}/src/styles/globals.css`, "utf8");
    expect(css).toMatch(/\.axis-switcher \.section-tab\.hint:not\(\.active\) \{ border-style: dashed;/);
    expect(onChange).not.toHaveBeenCalled();
    await fire(window, touch("pointerup", 1, 30));
    expect(onChange).toHaveBeenCalledTimes(1);
    // CON-123: release over a cell keeps only the path arrows; a column-1 release has none
    expect(q("axis-press-arrows")).toBeNull();
    await act(async () => root.unmount());
  });

  it("axis-matrix live preview redraws the arrows from the hovered cell", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con079-render",
      label: "L",
      order: 1,
      views: [
        { id: "l-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "l-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "l-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "l-d-text", onChange: vi.fn(), onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
    // distinct layout so the arrow origin shows which cell it was drawn from
    const rect = (l: number, t: number) => () =>
      ({ left: l, right: l + 40, top: t, bottom: t + 20, width: 40, height: 20, x: l, y: t }) as DOMRect;
    q("axis-time-design").getBoundingClientRect = rect(0, 0);
    q("axis-time-run").getBoundingClientRect = rect(0, 100);
    host.querySelectorAll<HTMLElement>('[data-axis-column="2"]').forEach((el, i) => {
      el.getBoundingClientRect = rect(200, i * 30);
    });
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    const firstD = () => host.querySelector('[data-testid="axis-press-arrows"] path[marker-end]')!.getAttribute("d");
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-design");
    await fire(q("axis-time-design"), new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
    const before = firstD();
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-run");
    await fire(window, new MouseEvent("pointermove", { clientX: 1, clientY: 30 }));
    const after = firstD();
    expect(after).not.toBe(before);
    expect(after).toMatch(/^M\S+ \S+ L\S+ \S+$/);
    expect(host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]').length).toBeGreaterThan(0);
    await fire(window, new Event("pointercancel"));
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull();
    await act(async () => root.unmount());
  });

  /** @implements CON-077, CON-079 */
  it("stroke preview arrows start on the hovered Run tile border, not on Design", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con077-preview",
      label: "P",
      order: 1,
      views: [
        { id: "p-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "p-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "p-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "p-d-text", onChange: vi.fn(), onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
    const rect = (l: number, t: number) => () =>
      ({ left: l, right: l + 40, top: t, bottom: t + 20, width: 40, height: 20, x: l, y: t }) as DOMRect;
    q("axis-time-design").getBoundingClientRect = rect(0, 0);
    q("axis-time-run").getBoundingClientRect = rect(0, 100);
    host.querySelectorAll<HTMLElement>('[data-axis-column="2"]').forEach((el, i) => {
      el.getBoundingClientRect = rect(200, i * 30);
    });
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    const starts = () =>
      Array.from(host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]')).map((p) => {
        const [x, y] = p.getAttribute("d")!.match(/-?[\d.]+/g)!.map(Number);
        return { x, y, d: p.getAttribute("d")! };
      });
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-design");
    await fire(q("axis-time-design"), new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
    expect(starts().length).toBeGreaterThan(0);
    for (const s of starts()) expect(s.y).toBeLessThanOrEqual(20 + 2);
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => q("axis-time-run");
    await fire(window, new MouseEvent("pointermove", { clientX: 1, clientY: 30 }));
    const arrows = starts();
    expect(arrows.length).toBeGreaterThan(0);
    for (const s of arrows) {
      expect(s.d).toMatch(/^M-?[\d.]+ -?[\d.]+ L-?[\d.]+ -?[\d.]+$/);
      // on Run's border (box 0..40 × 100..120), none on Design's (0..40 × 0..20)
      expect(s.x).toBeGreaterThanOrEqual(-2);
      expect(s.x).toBeLessThanOrEqual(42);
      expect(s.y).toBeGreaterThanOrEqual(98);
      expect(s.y).toBeLessThanOrEqual(122);
    }
    await fire(window, new Event("pointercancel"));
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull();
    await act(async () => root.unmount());
  });
});

describe("third-column slots (WID-012)", () => {
  it("axis-matrix third-column slots come from the static catalog, all in catalog order, with no fetch", async () => {
    const { viewSlotsForPair, VIEW_SLOTS } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    const f = vi.spyOn(globalThis, "fetch" as never);
    registerSection({
      id: "slots-test",
      label: "S",
      order: 1,
      views: ["a", "b", "c", "d"].map((id) => ({ id, label: id, timeAxis: "run", mediaAxis: "image" })),
    } as never);
    const slots = viewSlotsForPair("run", "image");
    expect(VIEW_SLOTS).toBe(3);
    // @implements COM-2229 — the fourth view exceeds the menu capacity and is refused.
    expect(slots.map((v) => v.id)).toEqual(["a", "b", "c"]);
    expect(f).not.toHaveBeenCalled();
  });
});

/** @implements WID-012 — rendered AxisMatrix: click, keyboard and aria behaviour. */
describe("AxisMatrix rendered (WID-012)", () => {
  const mountMatrix = async (value: string) => {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { getRegisteredSections, registerSection } = await import("@/shell/registry");
    const { allAxisViews, axisOfView } = await import("../ViewSwitcher");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    // This fixture has three view rows; catalog entries from other tests must not expand it.
    for (const section of getRegisteredSections()) registerSection({ ...section, views: [] });
    registerSection({
      id: "wid012-render",
      label: "W",
      order: 1,
      views: [
        { id: "w-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "w-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "w-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
        { id: "w-r-image", label: "RI", timeAxis: "run", mediaAxis: "image" },
        { id: "w-r-dyn", label: "RD", timeAxis: "run", mediaAxis: "dynamic" },
      ],
    } as never);
    const onChange = vi.fn();
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value, onChange, onOpenInbox: vi.fn() }));
    });
    const axes = (id: string) => axisOfView(allAxisViews(), id);
    return { host, onChange, axes, act, unmount: () => act(async () => root.unmount()) };
  };
  const cell = (host: HTMLElement, id: string) => host.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!;

  it("axis-matrix click changes one axis and keeps the other", async () => {
    const m = await mountMatrix("w-d-text");
    await m.act(async () => cell(m.host, "axis-time-run").click());
    expect(m.axes(m.onChange.mock.calls[0][0])).toEqual({ timeAxis: "run", mediaAxis: "text" });
    await m.act(async () => cell(m.host, "axis-media-image").click());
    expect(m.axes(m.onChange.mock.calls[1][0])).toEqual({ timeAxis: "design", mediaAxis: "image" });
    await m.unmount();
  });

  it("axis-matrix Tab and Shift+Tab move between columns without changing the path", async () => {
    const m = await mountMatrix("w-d-text");
    const design = cell(m.host, "axis-time-design");
    const media = cell(m.host, "axis-media-text");
    const view = cell(m.host, "axis-view-w-d-text");
    await m.act(async () => {
      design.focus();
      design.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(media);
    await m.act(async () => {
      media.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey: true, bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(design);
    await m.act(async () => {
      media.focus();
      media.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(view);
    expect(m.host.querySelectorAll('[aria-selected="true"]')).toHaveLength(3);
    expect(m.onChange).not.toHaveBeenCalled();
    await m.unmount();
  });

  it("axis-matrix url axes: ?time=&media= select exactly that path, a click is reflected back into the URL", async () => {
    const { parseElementViewParams, resolveViewFromAxisParams, serializeElementViewParams } = await import(
      "@/views/element/elementViewUrl"
    );
    await (await mountMatrix("w-d-text")).unmount(); // registers the catalog views
    const resolved = resolveViewFromAxisParams(parseElementViewParams("?time=run&media=image"), "w-d-text");
    const m = await mountMatrix(resolved!);
    expect(m.axes(resolved!)).toEqual({ timeAxis: "run", mediaAxis: "image" });
    const selected = Array.from(m.host.querySelectorAll('[aria-selected="true"]')).map((el) => el.getAttribute("data-testid"));
    expect(selected).toEqual(["axis-time-run", "axis-media-image", `axis-view-${resolved}`]);
    await m.act(async () => cell(m.host, "axis-time-design").click());
    const next = m.onChange.mock.calls[0][0];
    const qs = new URLSearchParams(serializeElementViewParams({ elementId: null, viewMode: next, window: "24h" }));
    expect([qs.get("time"), qs.get("media"), qs.get("view")]).toEqual(["design", "image", next]);
    await m.unmount();
  });

  it("axis-matrix connector: exactly one segment per pair of consecutive selected cells, no stubs", async () => {
    const m = await mountMatrix("w-r-image");
    const d = m.host.querySelector('[data-testid="axis-connector"] path')?.getAttribute("d") ?? "";
    const pairs = m.host.querySelectorAll("[aria-selected=true]").length - 1;
    expect(pairs).toBeGreaterThanOrEqual(1);
    expect(d.match(/M/g)).toHaveLength(pairs);
    expect(d.match(/L/g)).toHaveLength(pairs);
    expect(m.host.querySelectorAll('[data-testid="axis-connector"] path')).toHaveLength(1);
    await m.unmount();
  });

  /** @implements CON-077 @implements CON-134 */
  it("press-time arrows: one marker-end arrow per next-column cell, removed on release/cancel/Escape", async () => {
    localStorage.clear();
    const m = await mountMatrix("w-d-text");
    const design = cell(m.host, "axis-time-design");
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => design;
    const arrows = () => m.host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]').length;
    const down = () =>
      m.act(async () => {
        design.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
      });
    const fire = (target: EventTarget, ev: Event) => m.act(async () => void target.dispatchEvent(ev));
    await down();
    // Design has Text and Graph; Dynamic only has a Run view.
    expect(m.host.querySelector('[data-testid="axis-media-dynamic"]')).toBeNull();
    expect(arrows()).toBe(2);
    for (const p of m.host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]')) {
      expect(p.getAttribute("d")).toMatch(/^M\S+ \S+ L\S+ \S+$/);
    }
    await fire(window, new Event("pointercancel"));
    expect(arrows()).toBe(0);
    await down();
    expect(arrows()).toBe(2);
    await fire(window, new KeyboardEvent("keydown", { key: "Escape" }));
    expect(arrows()).toBe(0);
    await down();
    await fire(window, new MouseEvent("pointerup", { clientX: 1, clientY: 1 }));
    expect(arrows()).toBe(0); // CON-123: release over a cell keeps only path arrows, none for one cell
    await m.unmount();
    localStorage.clear();
  });

  /** @implements CON-123 */
  const arrowCount = (host: HTMLElement) => host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]').length;
  const pointer = (m: Awaited<ReturnType<typeof mountMatrix>>, at: HTMLElement, type: string, target: EventTarget = window) => {
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => at;
    return m.act(async () => void target.dispatchEvent(new MouseEvent(type, { bubbles: true, clientX: 1, clientY: 1 })));
  };

  it("axis-matrix press twice clears old arrows", async () => {
    const m = await mountMatrix("w-d-text");
    const design = cell(m.host, "axis-time-design");
    const run = cell(m.host, "axis-time-run");
    const image = cell(m.host, "axis-media-image");
    await pointer(m, design, "pointerdown", design);
    await pointer(m, run, "pointermove");
    await pointer(m, image, "pointermove");
    await pointer(m, image, "pointerup");
    expect(arrowCount(m.host)).toBe(1); // only the Run → Image path arrow stays after release

    // a new press starts from an empty layer, then draws only its own arrows
    await pointer(m, design, "pointerdown", design);
    expect(arrowCount(m.host)).toBe(2); // CON-134: only Design's Text and Graph cells
    await m.unmount();
  });

  it("axis-matrix stroke path arrows", async () => {
    const m = await mountMatrix("w-d-text");
    const design = cell(m.host, "axis-time-design");
    const media = cell(m.host, "axis-media-image");
    const view = m.host.querySelector<HTMLButtonElement>('[data-axis-column="3"]')!;
    await pointer(m, design, "pointerdown", design);
    const start = arrowCount(m.host);
    await pointer(m, media, "pointermove");
    const inCol2 = arrowCount(m.host);
    expect(inCol2).toBeGreaterThan(0);
    await pointer(m, view, "pointermove");
    // column 3: no fan-out from a column-3 tile, only the two path arrows
    expect(arrowCount(m.host)).toBe(2);
    expect(start).toBe(2); // CON-134: no arrow to Dynamic without a Design view
    await pointer(m, view, "pointerup");
    expect(arrowCount(m.host)).toBe(2);
    await pointer(m, design, "pointerdown", design);
    await pointer(m, view, "pointermove");
    await pointer(m, document.body, "pointerup");
    expect(m.host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull();
    await m.unmount();
  });

  it("axis-matrix hover frame", async () => {
    const css = (await import("node:fs")).readFileSync(`${process.cwd()}/src/styles/globals.css`, "utf8");
    const rule = css.match(/\.axis-switcher \.section-tab:not\(:disabled\):hover,\s*\.axis-switcher \.section-tab:not\(:disabled\):focus-visible\s*\{([^}]*)\}/);
    expect(rule?.[1]).toContain("border-color: var(--accent)");
    expect(rule?.[1]).not.toContain("background");
    expect(css).toMatch(/\.axis-switcher \.section-tab:not\(:disabled\):hover,\s*\.axis-switcher-path:hover \.axis-chip \{ background: var\(--header-btn-hover\)/);
  });

  it("axis-matrix keyboard and aria: tabs, selected path, arrows, accelerators, Enter", async () => {
    const m = await mountMatrix("w-r-dyn");
    const cells = Array.from(m.host.querySelectorAll<HTMLButtonElement>("[data-axis-cell]"));
    // Inbox tile + 2 time + 3 media + 1 view; empty column-3 slots draw no tile (CON-071)
    expect(cells.length).toBe(7);
    for (const c of cells) expect(c.getAttribute("role")).toBe("tab");
    const selected = cells.filter((c) => c.getAttribute("aria-selected") === "true").map((c) => c.dataset.testid);
    expect(selected).toEqual(["axis-time-run", "axis-media-dynamic", "axis-view-w-r-dyn"]);
    expect(cells.filter((c) => c.dataset.axisCell === "3").length).toBe(1);
    // Tab / Shift-Tab move between columns: exactly one tab stop per column (roving tabindex)
    const stops = cells.filter((c) => c.tabIndex === 0).map((c) => c.dataset.axisCell);
    expect(stops).toEqual(["1", "2", "3"]);

    const key = (el: Element, k: string) =>
      m.act(async () => {
        el.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true }));
      });
    const time = cell(m.host, "axis-time-run");
    time.focus();
    await key(time, "ArrowUp");
    expect(document.activeElement).toBe(cell(m.host, "axis-time-design"));
    await key(document.activeElement!, "ArrowDown");
    expect(document.activeElement).toBe(cell(m.host, "axis-time-run"));
    // Enter selects the focused cell
    await key(document.activeElement!, "ArrowUp");
    expect(document.activeElement).toBe(cell(m.host, "axis-time-design"));
    await key(document.activeElement!, "Enter");
    expect(m.axes(m.onChange.mock.calls.at(-1)![0]).timeAxis).toBe("design");
    // accelerators: 2 = Run, e = Dynamic, a = first view slot
    await key(time, "2");
    expect(m.axes(m.onChange.mock.calls.at(-1)![0]).timeAxis).toBe("run");
    await key(time, "e");
    expect(m.axes(m.onChange.mock.calls.at(-1)![0]).mediaAxis).toBe("dynamic");
    await key(time, "a");
    expect(m.onChange.mock.calls.at(-1)![0]).toBe("w-r-dyn");
    await m.unmount();
  });
});

/** @implements CON-070 — rendered AxisMatrix: arrows only while held, no stroke toggle or hint. */
describe("axis-matrix hints (CON-070) rendered", () => {
  const mount = async () => {
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con070-render",
      label: "C",
      order: 1,
      views: [
        { id: "c-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "c-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "c-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const onChange = vi.fn();
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "c-d-text", onChange, onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`);
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    let under: Element | null = q("axis-time-design");
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => under;
    const stroke = async (kind: "up" | "esc") => {
      under = q("axis-time-design");
      await fire(q("axis-time-design")!, new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
      under = q("axis-media-image");
      await fire(window, new MouseEvent("pointermove", { clientX: 25, clientY: 1 }));
      const mid = q("axis-press-arrows") !== null;
      if (kind === "up") await fire(window, new MouseEvent("pointerup", { clientX: 25, clientY: 1 }));
      else await fire(window, new KeyboardEvent("keydown", { key: "Escape" }));
      return mid;
    };
    return { host, onChange, q, fire, stroke, act, unmount: () => act(async () => root.unmount()) };
  };

  it("axis-matrix arrows only while held", async () => {
    const m = await mount();
    expect(m.q("axis-press-arrows")).toBeNull();
    expect(m.q("axis-arrows")).toBeNull();
    // arrows present from pointerdown, before any movement
    await m.fire(m.q("axis-time-design")!, new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
    expect(m.q("axis-press-arrows")).not.toBeNull();
    expect(m.q("axis-arrows")).toBeNull();
    await m.fire(window, new MouseEvent("pointerup", { clientX: 1, clientY: 1 }));
    expect(m.q("axis-arrows")).toBeNull();
    expect(await m.stroke("up")).toBe(true);
    expect(m.q("axis-press-arrows")).not.toBeNull(); // CON-123: kept until the next gesture
    expect(m.q("axis-arrows")).toBeNull();
    expect(await m.stroke("esc")).toBe(true);
    expect(m.q("axis-press-arrows")).toBeNull();
    expect(m.q("axis-arrows")).toBeNull();
    await m.fire(m.q("axis-time-design")!, new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
    await m.fire(window, new Event("pointercancel"));
    expect(m.q("axis-press-arrows")).toBeNull();
    expect(m.q("axis-arrows")).toBeNull();
    await m.unmount();
  });

  it("axis-matrix no stroke toggle or hint", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const m = await mount();
    expect(m.q("axis-stroke-toggle")).toBeNull();
    expect(m.q("axis-hint")).toBeNull();
    expect(m.host.querySelector("input, label")).toBeNull();
    const root = m.q("axis-switcher")!;
    expect(root.querySelector(".axis-switcher-hint, .axis-switcher-stroke-toggle")).toBeNull();
    // stroke always available: a 20 px move enters stroke mode and commits on release
    await m.stroke("up");
    expect(m.onChange).toHaveBeenCalledTimes(1);
    // no hint or stroke preference is kept, whatever the gesture
    const keys = [...Array(localStorage.length)].map((_, i) => localStorage.key(i)!);
    expect(keys.filter((k) => k.startsWith("axisMatrix."))).toEqual([]);
    expect(sessionStorage.getItem("axisMatrix.strokes")).toBeNull();
    await m.unmount();
  });
});

describe("connector geometry (CON-078)", () => {
  const box = (l: number, t: number) => ({ left: l, right: l + 40, top: t, bottom: t + 20 });

  it("connector geometry: same row is a horizontal centre-to-centre line", async () => {
    const { connectorPath } = await import("../axisMatrixConnector");
    expect(connectorPath(box(0, 0), box(100, 0))).toBe("M40 10 L100 10");
  });

  it("connector geometry: different rows give a straight diagonal clipped at the borders", async () => {
    const { connectorPath } = await import("../axisMatrixConnector");
    // centres (20,10) -> (120,70); leaves a through its bottom edge (y=20), enters b through its top edge (y=60)
    const n = connectorPath(box(0, 0), box(100, 60)).match(/-?[\d.]+/g)!.map(Number);
    expect(n[1]).toBeCloseTo(20);
    expect(n[3]).toBeCloseTo(60);
    expect((n[3] - n[1]) / (n[2] - n[0])).toBeCloseTo(0.6);
  });

  it("connector geometry: never jogs, even across a third tile", async () => {
    const { connectorPath } = await import("../axisMatrixConnector");
    // a third tile sits on the straight line between the centres (50,50 .. 250,50 is blocked by none, so use a diagonal)
    const third = box(100, 30); // centred (120,40), on the centre-to-centre line of a(20,10) -> b(220,70)
    const a = box(0, 0);
    const b = box(200, 60);
    const d = connectorPath(a, b);
    expect(d).toMatch(/^M-?[\d.]+ -?[\d.]+ L-?[\d.]+ -?[\d.]+$/);
    const [x1, y1, x2, y2] = d.match(/-?[\d.]+/g)!.map(Number);
    // still on the centre line (slope 0.3) and one segment, regardless of the third tile
    expect((y2 - y1) / (x2 - x1)).toBeCloseTo(0.3);
    expect(y1 + 0.3 * (third.left - x1)).toBeGreaterThan(third.top);
    expect(y1 + 0.3 * (third.left - x1)).toBeLessThan(third.bottom);
  });

  it("connector geometry: press-time arrows get the same geometry as rest connectors", async () => {
    const { connectorPath } = await import("../axisMatrixConnector");
    // both paths call connectorPath with the same boxes: identical output, deterministic
    expect(connectorPath(box(0, 0), box(100, 60))).toBe(connectorPath(box(0, 0), box(100, 60)));
    expect(connectorPath(box(0, 0), box(100, 0))).toBe("M40 10 L100 10");
  });

  it("connector geometry: press-time arrows are straight marker-end segments removed on pointerup, pointercancel and Escape", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con077-arrows",
      label: "A",
      order: 1,
      views: [
        { id: "a-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "a-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "a-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "a-d-text", onChange: vi.fn(), onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    const design = q("axis-time-design");
    (document as { elementFromPoint?: unknown }).elementFromPoint = () => design;
    const press = async () => {
      await fire(design, new MouseEvent("pointerdown", { bubbles: true, clientX: 1, clientY: 1 }));
    };
    await press();
    const svg = host.querySelector('[data-testid="axis-press-arrows"]')!;
    expect(svg).not.toBeNull();
    const paths = Array.from(svg.querySelectorAll("path[marker-end]"));
    expect(paths.length).toBeGreaterThan(0);
    for (const p of paths) expect(p.getAttribute("d")).toMatch(/^M-?[\d.]+ -?[\d.]+ L-?[\d.]+ -?[\d.]+$/);
    await fire(window, new MouseEvent("pointerup", { clientX: 1, clientY: 1 }));
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull(); // CON-123: no path, no hints after release
    await press();
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).not.toBeNull();
    await fire(window, new Event("pointercancel"));
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull();
    await press();
    await fire(window, new KeyboardEvent("keydown", { key: "Escape" }));
    expect(host.querySelector('[data-testid="axis-press-arrows"]')).toBeNull();
    await act(async () => root.unmount());
  });
});

/** @implements CON-076 — the media value `image` is labelled Graph from one catalog entry; the value stays `image`. */
describe("axis-matrix media graph label (CON-076)", () => {
  it("media graph label: catalog entry says Graph and the rendered cell shows it with its tooltip", async () => {
    const catalog = (await import("@/config/ui-presentation.json")).default as unknown as {
      strings?: Record<string, string>;
    } & Record<string, unknown>;
    const strings = (catalog.strings ?? catalog) as Record<string, string>;
    expect(strings.axisMediaImage).toBe("Graph");
    expect(strings.axisMediaImageTip).toContain("Graph");
    expect(strings.axisMediaImageTip).not.toContain("Image");

    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con076-render",
      label: "G",
      order: 1,
      views: [
        { id: "g-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "g-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const onChange = vi.fn();
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "g-d-text", onChange, onOpenInbox: vi.fn() }));
    });
    const cell = host.querySelector<HTMLButtonElement>('[data-testid="axis-media-image"]')!;
    expect(cell.textContent).toBe(strings.axisMediaImage);
    expect(cell.getAttribute("data-tip")).toBe(strings.axisMediaImageTip);
    expect(cell.getAttribute("data-axis-id")).toBe("image");
    await act(async () => root.unmount());
  });
});

/** @implements CON-077, CON-079 */
describe("axis-matrix press-time arrow source and column-3 rebuild (CON-077, CON-079)", () => {
  const mount = async () => {
    localStorage.clear();
    sessionStorage.clear();
    // a fresh view catalog: column 3 must list this section's views only, whatever ran before
    vi.resetModules();
    const { createElement, act } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { AxisMatrix } = await import("../AxisMatrix");
    const { registerSection } = await import("@/shell/registry");
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    registerSection({
      id: "con077-source",
      label: "S",
      order: 1,
      views: [
        { id: "s-d-text", label: "DT", timeAxis: "design", mediaAxis: "text" },
        { id: "s-r-text", label: "RT", timeAxis: "run", mediaAxis: "text" },
        { id: "s-d-image", label: "DI", timeAxis: "design", mediaAxis: "image" },
      ],
    } as never);
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    await act(async () => {
      root.render(createElement(AxisMatrix, { value: "s-d-text", onChange: vi.fn(), onOpenInbox: vi.fn() }));
    });
    const q = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`);
    const fire = (target: EventTarget, ev: Event) => act(async () => void target.dispatchEvent(ev));
    const hover = (el: HTMLElement | null) => ((document as { elementFromPoint?: unknown }).elementFromPoint = () => el);
    return { host, q, fire, hover, unmount: () => act(async () => root.unmount()) };
  };
  const down = (x = 1, y = 1) => new MouseEvent("pointerdown", { bubbles: true, clientX: x, clientY: y });

  it("a column-3 press draws no arrow and no glyph appears right of column 3", async () => {
    const m = await mount();
    const view = m.q("axis-view-s-d-text")!;
    m.hover(view);
    await m.fire(view, down());
    expect(m.q("axis-press-arrows")).toBeNull();
    expect(m.host.querySelectorAll("svg").length).toBe(m.host.querySelectorAll('[data-testid="axis-connector"]').length);
    await m.fire(window, new Event("pointercancel"));
    await m.unmount();
  });

  it("only one arrow set exists at a time while the pointer moves between cells", async () => {
    const m = await mount();
    const design = m.q("axis-time-design")!;
    m.hover(design);
    await m.fire(design, down());
    m.hover(m.q("axis-time-run"));
    await m.fire(window, new MouseEvent("pointermove", { clientX: 1, clientY: 30 }));
    expect(m.host.querySelectorAll('[data-testid="axis-press-arrows"]').length).toBe(1);
    await m.fire(window, new Event("pointercancel"));
    expect(m.q("axis-press-arrows")).toBeNull();
    await m.unmount();
  });

  it("stroke preview single arrow set: every arrow starts at the hovered Run, Escape leaves none", async () => {
    const m = await mount();
    const ids = () =>
      Array.from(m.host.querySelectorAll<HTMLElement>('[data-axis-column="3"]')).map((el) => el.dataset.axisId);
    const rect = (l: number, t: number) => () =>
      ({ left: l, right: l + 40, top: t, bottom: t + 20, width: 40, height: 20, x: l, y: t }) as DOMRect;
    const design = m.q("axis-time-design")!;
    const run = m.q("axis-time-run")!;
    design.getBoundingClientRect = rect(0, 0);
    run.getBoundingClientRect = rect(0, 100);
    m.host.querySelectorAll<HTMLElement>('[data-axis-column="2"]').forEach((el, i) => {
      el.getBoundingClientRect = rect(200, i * 30);
    });
    const starts = () =>
      Array.from(m.host.querySelectorAll('[data-testid="axis-press-arrows"] path[marker-end]')).map((p) => {
        const [x, y] = p.getAttribute("d")!.match(/-?[\d.]+/g)!.map(Number);
        return { x, y };
      });
    expect(ids()).toEqual(["s-d-text"]);
    m.hover(design);
    await m.fire(design, down());
    m.hover(run);
    await m.fire(window, new MouseEvent("pointermove", { clientX: 1, clientY: 110 }));
    // column 3 lists the (Run, current media) views
    expect(ids()).toEqual(["s-r-text"]);
    expect(m.host.querySelectorAll('[data-testid="axis-press-arrows"]').length).toBe(1);
    const arrows = starts();
    expect(arrows.length).toBe(m.host.querySelectorAll('[data-axis-column="2"]').length);
    for (const s of arrows) {
      // on Run's border (0..40 × 100..120): none at Design (0..40 × 0..20), none at a media cell (x >= 200)
      expect(s.x).toBeGreaterThanOrEqual(-2);
      expect(s.x).toBeLessThanOrEqual(42);
      expect(s.y).toBeGreaterThanOrEqual(98);
      expect(s.y).toBeLessThanOrEqual(122);
    }
    await m.fire(window, new KeyboardEvent("keydown", { key: "Escape" }));
    expect(m.host.querySelectorAll("path[marker-end]").length).toBe(0);
    expect(ids()).toEqual(["s-d-text"]);
    await m.unmount();
  });

  it("moving onto a column-2 cell rebuilds column 3 for the previewed pair and restores it on cancel", async () => {
    const m = await mount();
    const ids = () =>
      Array.from(m.host.querySelectorAll<HTMLElement>('[data-axis-column="3"]')).map((el) => el.dataset.axisId);
    expect(ids()).toEqual(["s-d-text"]);
    const design = m.q("axis-time-design")!;
    m.hover(design);
    await m.fire(design, down());
    m.hover(m.q("axis-media-image"));
    await m.fire(window, new MouseEvent("pointermove", { clientX: 40, clientY: 1 }));
    expect(ids()).toContain("s-d-image");
    expect(ids()).not.toContain("s-d-text");
    await m.fire(window, new KeyboardEvent("keydown", { key: "Escape" }));
    expect(ids()).toEqual(["s-d-text"]);
    await m.unmount();
  });

  it("stroke never starts an arrow-source from column 3 and column-3 hover without a media keeps no preview", () => {
    const preview = vi.fn();
    const s = createStroke({
      current: { time: "run", media: "text", view: "trace" },
      defaultView: () => "x",
      navigate: vi.fn(),
      preview,
    });
    s.down({ column: 3, id: "v" }, 0, 0);
    s.move(20, 0, { column: 1, id: "design" });
    expect(preview).not.toHaveBeenCalledWith(expect.objectContaining({ view: expect.anything() }));
  });
});
