// @vitest-environment jsdom
/** @implements CON-108 @implements WID-109 — panel resizer keyboard operation and separator semantics. */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KEYBOARD_STEP, useResizable } from "../useResizable";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Panels() {
  const left = useResizable({ storageKey: "t-left", defaultWidth: 300, min: 200, max: 500 });
  const right = useResizable({ storageKey: "t-right", defaultWidth: 400, min: 280, max: 700, grow: "left" });
  return (
    <>
      <div className="panel-resizer" data-testid="panel-left-resizer" {...left.handleProps} />
      <div className="panel-resizer" data-testid="panel-right-resizer" {...right.handleProps} />
    </>
  );
}

function ViewportPanel({ boundsElement }: { boundsElement?: HTMLElement } = {}) {
  const resize = useResizable({
    storageKey: "viewport-panel",
    defaultWidth: 320,
    min: 280,
    max: () => (boundsElement?.clientWidth ?? window.innerWidth) - 400,
    boundsElement,
    grow: "left",
  });
  return <div data-testid="viewport-panel" style={{ width: resize.width }} {...resize.handleProps} />;
}

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  window.localStorage.clear();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => root.render(<Panels />));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const get = (id: string) => host.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
const press = (el: HTMLElement, key: string) =>
  act(() => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
const now = (el: HTMLElement) => Number(el.getAttribute("aria-valuenow"));

describe("panel resizer keyboard", () => {
  it("keeps room for the list when the sidebar reduces the main area without a window resize", () => {
    let mainWidth = 1440;
    Object.defineProperty(host, "clientWidth", { get: () => mainWidth });
    let notifyResize: () => void;
    const observe = vi.fn();
    const disconnect = vi.fn();
    vi.stubGlobal("ResizeObserver", class {
      constructor(callback: ResizeObserverCallback) {
        notifyResize = () => callback([], this as unknown as ResizeObserver);
      }
      observe = observe;
      disconnect = disconnect;
    });
    act(() => root.render(<ViewportPanel boundsElement={host} />));
    const panel = get("viewport-panel");
    expect(observe).toHaveBeenCalledWith(host);
    press(panel, "End");
    expect(panel.style.width).toBe("1040px");

    act(() => {
      mainWidth = 1100;
      notifyResize();
    });
    expect(panel.style.width).toBe("700px");
    act(() => root.render(null));
    expect(disconnect).toHaveBeenCalledOnce();
  });

  it("keeps room for the list when the viewport narrows with a wide detail panel open", () => {
    const initialWidth = window.innerWidth;
    try {
      window.innerWidth = 1440;
      act(() => root.render(<ViewportPanel />));
      const panel = get("viewport-panel");
      press(panel, "End");
      expect(panel.style.width).toBe("1040px");

      act(() => {
        window.innerWidth = 1100;
        window.dispatchEvent(new Event("resize"));
      });
      expect(panel.style.width).toBe("700px");
      expect(now(panel)).toBe(700);
    } finally {
      window.innerWidth = initialWidth;
    }
  });

  it.each(["panel-left-resizer", "panel-right-resizer"])("%s is a focusable vertical separator", (id) => {
    const el = get(id);
    expect(el.getAttribute("role")).toBe("separator");
    expect(el.getAttribute("aria-orientation")).toBe("vertical");
    expect(el.tabIndex).toBe(0);
    expect(el.getAttribute("aria-valuenow")).not.toBeNull();
  });

  it("arrow keys step by 16 px and aria-valuenow follows (left panel)", () => {
    const el = get("panel-left-resizer");
    expect(now(el)).toBe(300);
    press(el, "ArrowRight");
    expect(now(el)).toBe(300 + KEYBOARD_STEP);
    press(el, "ArrowLeft");
    press(el, "ArrowLeft");
    expect(now(el)).toBe(300 - KEYBOARD_STEP);
  });

  it("right panel grows on ArrowLeft (resizer on its left edge)", () => {
    const el = get("panel-right-resizer");
    press(el, "ArrowLeft");
    expect(now(el)).toBe(400 + KEYBOARD_STEP);
    press(el, "ArrowRight");
    press(el, "ArrowRight");
    expect(now(el)).toBe(400 - KEYBOARD_STEP);
  });

  it("Home gives the minimum and End the maximum", () => {
    for (const [id, min, max] of [
      ["panel-left-resizer", 200, 500],
      ["panel-right-resizer", 280, 700],
    ] as const) {
      const el = get(id);
      press(el, "Home");
      expect(now(el)).toBe(min);
      press(el, "End");
      expect(now(el)).toBe(max);
      expect(el.getAttribute("aria-valuemin")).toBe(String(min));
      expect(el.getAttribute("aria-valuemax")).toBe(String(max));
    }
  });
});
