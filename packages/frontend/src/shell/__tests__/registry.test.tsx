// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import {
  findView,
  getAllViews,
  getRegisteredSections,
  registerDetailSection,
  registerDiagramOverlay,
  registerHeaderAction,
  registerSection,
  registerViewTools,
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
    registerSection({ id: "s-order-c", label: "C", order: 30, views: [{ id: "c1", label: "C1", tip: "", component: Noop }] });
    registerSection({ id: "s-order-a", label: "A", order: 10, views: [{ id: "a1", label: "A1", tip: "", component: Noop }] });
    registerSection({ id: "s-order-b", label: "B", order: 20, views: [{ id: "b1", label: "B1", tip: "", component: Noop }] });

    const ids = getRegisteredSections()
      .filter((s) => s.id.startsWith("s-order-"))
      .map((s) => s.id);
    expect(ids).toEqual(["s-order-a", "s-order-b", "s-order-c"]);
  });

  it("replaces a section already registered under the same id, in place, rather than duplicating it", () => {
    registerSection({ id: "s-replace", label: "First", order: 5, views: [{ id: "r1", label: "R1", tip: "", component: Noop }] });
    registerSection({ id: "s-replace", label: "Second", order: 5, views: [{ id: "r2", label: "R2", tip: "", component: Noop }] });

    const matches = getRegisteredSections().filter((s) => s.id === "s-replace");
    expect(matches).toHaveLength(1);
    expect(matches[0].label).toBe("Second");
  });
});

describe("getAllViews / findView", () => {
  it("flattens every section's views, and finds one by id", () => {
    registerSection({
      id: "s-find",
      label: "Find",
      order: 40,
      views: [
        { id: "find-1", label: "Find 1", tip: "", component: Noop },
        { id: "find-2", label: "Find 2", tip: "", component: Noop, ownInspector: true },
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
