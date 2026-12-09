// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { allAxisViews, axisEligibleViews } from "@/components/ViewSwitcher";
import {
  findView,
  getAllViews,
  getRegisteredSections,
  getRegisteredViewIds,
  registerDetailSection,
  registerDiagramOverlay,
  registerHeaderAction,
  registerSection,
  registerView,
  registerViewTools,
  replacementOfView,
  useDetailSections,
  useHeaderActions,
  useRegisteredDiagramOverlays,
  useViewTools,
} from "../registry";

// Same direct react-dom/client + act() pattern as `components/__tests__/
// Tooltip.test.tsx` — no testing-library dependency in this package.
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Noop() {
  return null;
}

const roots: Root[] = [];
const containers: HTMLDivElement[] = [];

afterEach(() => {
  // COM-2229: the store is module-level and a cell holds at most three views,
  // so views registered by one test must not fill the cell for the next.
  for (const section of getRegisteredSections()) registerSection({ ...section, views: [] });
  for (const root of roots.splice(0)) {
    act(() => {
      root.unmount();
    });
  }
  for (const container of containers.splice(0)) {
    container.remove();
  }
});

/** Render `hook()` once, in a fresh container/root, and capture what it
 * returned — a minimal stand-in for `@testing-library/react`'s
 * `renderHook`, sufficient for this file's "does the store's snapshot
 * look right" assertions. A fresh root per call (rather than reusing one)
 * sidesteps needing to `act()`-wrap a registration call made *between*
 * two `renderHookOnce`s in the same test — that call's store update would
 * otherwise reach an already-mounted-but-not-yet-unmounted Harness
 * outside of `act()`. */
function renderHookOnce<T>(hook: () => T): T {
  let captured: T;
  function Harness() {
    captured = hook();
    return null;
  }
  const container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    const root = createRoot(container);
    roots.push(root);
    root.render(<Harness />);
  });
  containers.push(container);
  return captured!;
}

describe("registerSection", () => {
  it("sorts registered sections by `order`, regardless of registration order", () => {
    registerSection({ id: "s-order-c", label: "C", order: 30, views: [{ id: "c1", label: "C1", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });
    registerSection({ id: "s-order-a", label: "A", order: 10, views: [{ id: "a1", label: "A1", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });
    registerSection({ id: "s-order-b", label: "B", order: 20, views: [{ id: "b1", label: "B1", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });

    const ids = getRegisteredSections()
      .filter((s) => s.id.startsWith("s-order-"))
      .map((s) => s.id);
    expect(ids).toEqual(["s-order-a", "s-order-b", "s-order-c"]);
  });

  it("replaces a section already registered under the same id, in place, rather than duplicating it", () => {
    registerSection({ id: "s-replace", label: "First", order: 5, views: [{ id: "r1", label: "R1", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });
    registerSection({ id: "s-replace", label: "Second", order: 5, views: [{ id: "r2", label: "R2", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });

    const matches = getRegisteredSections().filter((s) => s.id === "s-replace");
    expect(matches).toHaveLength(1);
    expect(matches[0].label).toBe("Second");
  });

  // COM-669
  it("registers a view id once: same component is a no-op, a conflict is rejected with one console error", () => {
    const Other = () => null;
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    registerSection({ id: "s-a", label: "A", order: 6, views: [{ id: "dup-view", label: "A", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });
    registerSection({ id: "s-c", label: "C", order: 8, views: [{ id: "dup-view", label: "C", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop }] });
    expect(err).not.toHaveBeenCalled();
    registerSection({ id: "s-b", label: "B", order: 7, views: [{ id: "dup-view", label: "B", tip: "", timeAxis: "design", mediaAxis: "text", component: Other }] });

    expect(getAllViews().filter((v) => v.view.id === "dup-view")).toHaveLength(1);
    expect(findView("dup-view")?.section.id).toBe("s-a");
    expect(getRegisteredViewIds().filter((id) => id === "dup-view")).toHaveLength(1);
    expect(err).toHaveBeenCalledTimes(1);
    expect(err.mock.calls[0][0]).toContain("dup-view");
    expect(err.mock.calls[0][0]).toContain("s-a");
    expect(err.mock.calls[0][0]).toContain("s-b");
    err.mockRestore();
  });
});

describe("getAllViews / findView", () => {
  it("flattens every section's views, and finds one by id", () => {
    registerSection({
      id: "s-find",
      label: "Find",
      order: 40,
      views: [
        { id: "find-1", label: "Find 1", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop },
        { id: "find-2", label: "Find 2", tip: "", timeAxis: "design", mediaAxis: "text", component: Noop, ownInspector: true },
      ],
    });

    const all = getAllViews().filter((v) => v.section.id === "s-find");
    expect(all.map((v) => v.view.id)).toEqual(["find-1", "find-2"]);

    expect(findView("find-2")?.view.ownInspector).toBe(true);
    expect(findView("does-not-exist")).toBeNull();
  });
});

describe("registerHeaderAction + useHeaderActions", () => {
  it("does not register the exact same component twice", () => {
    function ActionA() {
      return null;
    }
    registerHeaderAction(ActionA);
    registerHeaderAction(ActionA);
    const actions = renderHookOnce(() => useHeaderActions());
    expect(actions.filter((a) => a === ActionA)).toHaveLength(1);
  });

  it("appends a different component alongside an existing one, in registration order", () => {
    function ActionB() {
      return null;
    }
    function ActionC() {
      return null;
    }
    const before = renderHookOnce(() => useHeaderActions()).length;
    // The first `renderHookOnce`'s Harness is still mounted (only
    // `afterEach` unmounts it) and subscribed to this store, so these
    // registrations synchronously notify it — wrap in `act()` so that
    // update isn't flagged as happening outside of React's control.
    act(() => {
      registerHeaderAction(ActionB);
      registerHeaderAction(ActionC);
    });
    const after = renderHookOnce(() => useHeaderActions());
    expect(after.slice(before)).toEqual([ActionB, ActionC]);
  });
});

describe("registerViewTools + useViewTools", () => {
  it("scopes tools to the exact view id they were registered for", () => {
    function ToolA() {
      return null;
    }
    function ToolB() {
      return null;
    }
    registerViewTools("view-tools-target", ToolA);
    registerViewTools("view-tools-other", ToolB);

    expect(renderHookOnce(() => useViewTools("view-tools-target"))).toEqual([ToolA]);
    expect(renderHookOnce(() => useViewTools("view-tools-other"))).toEqual([ToolB]);
    expect(renderHookOnce(() => useViewTools("view-tools-neither"))).toEqual([]);
  });
});

describe("registerDetailSection + useDetailSections", () => {
  it("sorts by `order`, defaulting a missing order to 100 (after everything explicit)", () => {
    registerDetailSection({ id: "detail-late", component: Noop });
    registerDetailSection({ id: "detail-early", order: 1, component: Noop });

    const ids = renderHookOnce(() => useDetailSections())
      .filter((s) => s.id === "detail-late" || s.id === "detail-early")
      .map((s) => s.id);
    expect(ids).toEqual(["detail-early", "detail-late"]);
  });
});

describe("registerDiagramOverlay + useRegisteredDiagramOverlays", () => {
  it("ignores a second registration under an id already registered", () => {
    const overlayA = { id: "overlay-dedup", useDiagramOverlay: () => ({}) };
    const overlayAAgain = { id: "overlay-dedup", useDiagramOverlay: () => ({}) };
    registerDiagramOverlay(overlayA);
    registerDiagramOverlay(overlayAAgain);

    const registered = renderHookOnce(() => useRegisteredDiagramOverlays()).filter(
      (o) => o.id === "overlay-dedup",
    );
    expect(registered).toEqual([overlayA]);
  });
});

// COM-1507
describe("registerView replace", () => {
  it("adds the view and removes the replaced ones in one update", () => {
    registerSection({
      id: "rv-sec",
      label: "RV",
      order: 99,
      views: [
        { id: "rv-trace", label: "t", tip: "t", timeAxis: "design", mediaAxis: "image", component: Noop },
        { id: "rv-editor", label: "e", tip: "e", timeAxis: "design", mediaAxis: "image", component: Noop },
      ],
    });
    registerView({
      sectionId: "rv-sec",
      view: { id: "rv-atlas", label: "a", tip: "a", component: () => null, timeAxis: "design", mediaAxis: "image" },
      replace: ["rv-trace", "rv-editor"],
    });
    const ids = getRegisteredSections().find((s) => s.id === "rv-sec")!.views.map((v) => v.id);
    expect(ids).toEqual(["rv-atlas"]);
  });
});

// COM-2226
describe("registration refuses axis-less views", () => {
  const cases = [
    ["neither", {}],
    ["time-only", { timeAxis: "run" }],
    ["media-only", { mediaAxis: "image" }],
  ] as const;

  for (const entry of ["registerView", "registerSection"] as const) {
    it.each(cases)(`${entry} rejects %s axes, names the view and places it nowhere`, (kind, axes) => {
      const err = vi.spyOn(console, "error").mockImplementation(() => {});
      try {
        const id = `ax-${entry}-${kind}`;
        const keep = { id: `${id}-keep`, label: "Keep", tip: "", component: Noop, timeAxis: "design", mediaAxis: "text" } as const;
        const view = { id, label: "Refused", tip: "", component: Noop, ...axes };
        registerSection({ id, label: "AX", order: 99, views: [keep] });
        if (entry === "registerView") registerView({ sectionId: id, view, replace: [keep.id] });
        else registerSection({ id, label: "AX", order: 99, views: [keep, view] });

        expect(err).toHaveBeenCalledTimes(1);
        expect(err.mock.calls[0][0]).toContain(`"${id}"`);
        expect(findView(id)).toBeNull();
        expect(getRegisteredViewIds()).not.toContain(id);
        expect(allAxisViews().some((v) => v.id === id)).toBe(false);
        expect(axisEligibleViews().some((v) => v.id === id)).toBe(false);
        expect(getRegisteredSections().find((s) => s.id === id)!.views).toEqual([keep]);
        expect(replacementOfView(keep.id)).toBe(keep.id);
      } finally {
        err.mockRestore();
      }
    });
  }
});

/** @implements COM-2229 */
describe("registration refuses views beyond the menu capacity of a cell", () => {
  it("registerView names the refused view and places it in no cell", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const cell = { timeAxis: "design", mediaAxis: "dynamic" } as const;
    const view = (id: string) => ({ id, label: id, tip: "", component: Noop, ...cell });
    registerSection({ id: "cap-test", label: "Cap", order: 50, views: ["cap-1", "cap-2", "cap-3"].map(view) });
    registerView({ sectionId: "cap-test", view: view("cap-4") });
    expect(getRegisteredViewIds()).not.toContain("cap-4");
    expect(getRegisteredViewIds()).toEqual(expect.arrayContaining(["cap-1", "cap-2", "cap-3"]));
    expect(error).toHaveBeenCalledTimes(1);
    expect(String(error.mock.calls[0][0])).toContain('"cap-4"');
    error.mockRestore();
  });

  it("registerSection counts views in other sections before accepting a batch", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const view = (id: string) => ({ id, label: id, tip: "", component: Noop, timeAxis: "design", mediaAxis: "dynamic" } as const);
    registerSection({ id: "cap-owner", label: "Owner", order: 50, views: [view("cap-1"), view("cap-2")] });
    registerSection({ id: "cap-batch", label: "Batch", order: 51, views: [view("cap-3"), view("cap-4")] });
    expect(getRegisteredViewIds()).toEqual(expect.arrayContaining(["cap-1", "cap-2", "cap-3"]));
    expect(findView("cap-4")).toBeNull();
    expect(error).toHaveBeenCalledTimes(1);
    expect(String(error.mock.calls[0][0])).toContain('"cap-4"');
    error.mockRestore();
  });

  it("a replacement in another section cannot bypass the cell capacity", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const view = (id: string) => ({ id, label: id, tip: "", component: Noop, timeAxis: "design", mediaAxis: "dynamic" } as const);
    registerSection({ id: "cap-owner", label: "Owner", order: 50, views: ["cap-1", "cap-2", "cap-3"].map(view) });
    registerSection({ id: "cap-other", label: "Other", order: 51, views: [] });
    registerView({ sectionId: "cap-other", view: view("cap-4"), replace: ["cap-1"] });
    expect(findView("cap-4")).toBeNull();
    expect(getRegisteredViewIds()).toEqual(expect.arrayContaining(["cap-1", "cap-2", "cap-3"]));
    expect(error).toHaveBeenCalledTimes(1);
    expect(String(error.mock.calls[0][0])).toContain('"cap-4"');
    error.mockClear();
    registerView({ sectionId: "cap-owner", view: view("cap-replacement"), replace: ["cap-1"] });
    expect(findView("cap-1")).toBeNull();
    expect(findView("cap-replacement")?.section.id).toBe("cap-owner");
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
  });
});
