// @vitest-environment jsdom
/**
 * @implements WID-040
 *
 * DOM-level interaction tests for the wheel/drag/double-click/brush wiring
 * in `useTimelineLanesInteraction.ts`, rendered through `TimelineLanes`
 * (its only consumer). The pure zoom/pan/brush/fit arithmetic itself is
 * covered by `viewportInteractions.test.ts`; these tests check that real
 * DOM events are wired to that arithmetic correctly — the part a pure unit
 * test can't see.
 *
 * jsdom has no `PointerEvent` constructor (only `MouseEvent`/`WheelEvent`),
 * so pointerdown/pointermove/pointerup are dispatched as `MouseEvent`s with
 * the pointer event `type` string — DOM dispatch matches listeners by
 * `event.type`, and the handlers here only read `clientX`/`button`/
 * `shiftKey`, all of which `MouseEvent` provides.
 */
import type { ComponentProps } from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TimelineLanes } from "../TimelineLanes";
import { createScaleMapping } from "../scaleMapping";
import { brushRangeFromPixels, fitDomain, panByPixels, zoomAtPixel } from "../viewportInteractions";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const WIDTH = 1000;
const DOMAIN_START = 0;
const DOMAIN_END = 100_000; // 100s over 1000px -> 100ms/px, matches viewportInteractions.test.ts.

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

function renderLanes(props: Partial<ComponentProps<typeof TimelineLanes>> = {}) {
  const onViewportChange = vi.fn();
  const onBrushSelect = vi.fn();
  act(() => {
    root.render(
      <TimelineLanes
        domainStart={DOMAIN_START}
        domainEnd={DOMAIN_END}
        fullStart={0}
        fullEnd={1_000_000}
        width={WIDTH}
        onViewportChange={onViewportChange}
        onBrushSelect={onBrushSelect}
        {...props}
      />,
    );
  });
  const el = container.querySelector<HTMLDivElement>(".timeline-lanes")!;
  return { el, onViewportChange, onBrushSelect };
}

function fire(target: EventTarget, type: string, init: MouseEventInit = {}) {
  act(() => {
    target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, ...init }));
  });
}

function fireWheel(target: EventTarget, init: WheelEventInit) {
  act(() => {
    target.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, ...init }));
  });
}

describe("TimelineLanes — wheel zoom", () => {
  it("zooms in around the cursor pixel on wheel-up (deltaY < 0)", () => {
    const { el, onViewportChange } = renderLanes();
    fireWheel(el, { clientX: 300, deltaY: -100, ctrlKey: true });

    const scale = createScaleMapping(DOMAIN_START, DOMAIN_END, WIDTH);
    const expected = zoomAtPixel(scale, 300, 0.85);
    expect(onViewportChange).toHaveBeenCalledTimes(1);
    const got = onViewportChange.mock.calls[0][0];
    expect(got.domainStart).toBeCloseTo(expected.domainStart, 6);
    expect(got.domainEnd).toBeCloseTo(expected.domainEnd, 6);
    expect(got.domainEnd - got.domainStart).toBeLessThan(DOMAIN_END - DOMAIN_START);
  });

  it("zooms out around the cursor pixel on wheel-down (deltaY > 0)", () => {
    const { el, onViewportChange } = renderLanes();
    fireWheel(el, { clientX: 300, deltaY: 100, ctrlKey: true });

    const scale = createScaleMapping(DOMAIN_START, DOMAIN_END, WIDTH);
    const expected = zoomAtPixel(scale, 300, 1 / 0.85);
    const got = onViewportChange.mock.calls[0][0];
    expect(got.domainStart).toBeCloseTo(expected.domainStart, 6);
    expect(got.domainEnd).toBeCloseTo(expected.domainEnd, 6);
    expect(got.domainEnd - got.domainStart).toBeGreaterThan(DOMAIN_END - DOMAIN_START);
  });

  it("keeps the time under the cursor fixed on screen after zooming", () => {
    const { el, onViewportChange } = renderLanes();
    const pivotPx = 300;
    const before = createScaleMapping(DOMAIN_START, DOMAIN_END, WIDTH);
    const pivotTime = before.pixelToTime(pivotPx);

    fireWheel(el, { clientX: pivotPx, deltaY: -100, ctrlKey: true });

    const { domainStart, domainEnd } = onViewportChange.mock.calls[0][0];
    const after = createScaleMapping(domainStart, domainEnd, WIDTH);
    expect(after.pixelToTime(pivotPx)).toBeCloseTo(pivotTime, 6);
  });
});

describe("TimelineLanes — plain wheel", () => {
  it("scrolls lanes vertically and does not change the viewport", () => {
    const { el, onViewportChange } = renderLanes();
    fireWheel(el, { clientX: 300, deltaY: 40 });
    expect(onViewportChange).not.toHaveBeenCalled();
  });
});

describe("TimelineLanes — drag to pan", () => {
  it("pans the domain by the drag delta and preserves the span", () => {
    const { el, onViewportChange } = renderLanes();
    fire(el, "pointerdown", { clientX: 500, button: 0 });
    fire(window, "pointermove", { clientX: 650 });

    const scale = createScaleMapping(DOMAIN_START, DOMAIN_END, WIDTH);
    const expected = panByPixels(scale, 150);
    const got = onViewportChange.mock.calls.at(-1)![0];
    expect(got.domainStart).toBeCloseTo(expected.domainStart, 6);
    expect(got.domainEnd).toBeCloseTo(expected.domainEnd, 6);
    expect(got.domainEnd - got.domainStart).toBeCloseTo(DOMAIN_END - DOMAIN_START, 6);

    fire(window, "pointerup", { clientX: 650 });
  });

  it("does not draw a brush overlay for a plain (non-Shift) drag", () => {
    const { el } = renderLanes();
    fire(el, "pointerdown", { clientX: 500, button: 0 });
    fire(window, "pointermove", { clientX: 560 });
    expect(container.querySelector(".timeline-lanes-brush")).toBeNull();
    fire(window, "pointerup", { clientX: 560 });
  });
});

describe("TimelineLanes — double-click to fit", () => {
  it("restores the full [fullStart, fullEnd] range on double-click", () => {
    const { el, onViewportChange } = renderLanes({ fullStart: 0, fullEnd: 500_000 });
    fire(el, "dblclick");
    expect(onViewportChange).toHaveBeenCalledWith(fitDomain(0, 500_000));
  });
});

describe("TimelineLanes — brush selection", () => {
  it("shows a live brush overlay while Shift-dragging", () => {
    const { el } = renderLanes();
    fire(el, "pointerdown", { clientX: 200, button: 0, shiftKey: true });
    fire(window, "pointermove", { clientX: 600 });

    const brushEl = container.querySelector<HTMLElement>(".timeline-lanes-brush");
    expect(brushEl).not.toBeNull();
    expect(brushEl!.style.left).toBe("200px");
    expect(brushEl!.style.width).toBe("400px");

    fire(window, "pointerup", { clientX: 600 });
  });

  it("commits a Shift-drag as the new viewport and reports the range via onBrushSelect", () => {
    const { el, onViewportChange, onBrushSelect } = renderLanes();
    fire(el, "pointerdown", { clientX: 200, button: 0, shiftKey: true });
    fire(window, "pointermove", { clientX: 600 });
    fire(window, "pointerup", { clientX: 600 });

    const scale = createScaleMapping(DOMAIN_START, DOMAIN_END, WIDTH);
    const expectedRange = brushRangeFromPixels(scale, 200, 600);
    expect(onBrushSelect).toHaveBeenCalledWith(expectedRange);
    expect(onViewportChange).toHaveBeenCalledWith({
      domainStart: expectedRange.start,
      domainEnd: expectedRange.end,
    });
    expect(container.querySelector(".timeline-lanes-brush")).toBeNull();
  });

  it("normalizes a right-to-left Shift-drag to a forward time range", () => {
    const { onBrushSelect, el } = renderLanes();
    fire(el, "pointerdown", { clientX: 600, button: 0, shiftKey: true });
    fire(window, "pointermove", { clientX: 200 });
    fire(window, "pointerup", { clientX: 200 });

    const [range] = onBrushSelect.mock.calls[0];
    expect(range.start).toBeLessThan(range.end);
  });

  it("treats a Shift-drag shorter than the click threshold as a no-op", () => {
    const { el, onViewportChange, onBrushSelect } = renderLanes();
    fire(el, "pointerdown", { clientX: 200, button: 0, shiftKey: true });
    fire(window, "pointermove", { clientX: 201 });
    fire(window, "pointerup", { clientX: 201 });

    expect(onBrushSelect).not.toHaveBeenCalled();
    expect(onViewportChange).not.toHaveBeenCalled();
  });

  it("also starts a brush on brushMode without Shift (toolbar toggle)", () => {
    const { el, onBrushSelect } = renderLanes({ brushMode: true });
    fire(el, "pointerdown", { clientX: 100, button: 0 });
    fire(window, "pointermove", { clientX: 400 });
    fire(window, "pointerup", { clientX: 400 });
    expect(onBrushSelect).toHaveBeenCalled();
  });
});
