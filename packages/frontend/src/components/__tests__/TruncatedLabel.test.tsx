// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TOOLTIP_DELAY_MS, TooltipLayer } from "../Tooltip";
import { isClipped, TruncatedLabel } from "../TruncatedLabel";

// See `Tooltip.test.tsx` — this file renders directly via
// `react-dom/client`, without a testing-library wrapper.
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let layerContainer: HTMLDivElement;
let layerRoot: Root;
let container: HTMLDivElement;
let root: Root;

/** jsdom does no layout, so `scrollWidth`/`clientWidth` are both 0 on
 * every element — the only two properties `isClipped` reads. Stub them on
 * the prototype so a label can be made to look clipped (or not). */
function setLayout(scrollWidth: number, clientWidth: number) {
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(scrollWidth);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(clientWidth);
}

function label(): HTMLElement {
  return container.querySelector(".element-title") as HTMLElement;
}

function currentTooltip(): HTMLElement | null {
  return document.querySelector(".ui-tooltip");
}

function hover(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
  });
  act(() => {
    vi.advanceTimersByTime(TOOLTIP_DELAY_MS);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  layerContainer = document.createElement("div");
  document.body.appendChild(layerContainer);
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    layerRoot = createRoot(layerContainer);
    layerRoot.render(<TooltipLayer />);
  });
});

afterEach(() => {
  act(() => {
    layerRoot.unmount();
  });
  layerContainer.remove();
  container.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

function render(text: string) {
  act(() => {
    root = createRoot(container);
    root.render(<TruncatedLabel className="element-title" text={text} />);
  });
}

describe("isClipped", () => {
  it("is false when the content fits (including a sub-pixel overshoot)", () => {
    const el = document.createElement("span");
    vi.spyOn(el, "scrollWidth", "get").mockReturnValue(101);
    vi.spyOn(el, "clientWidth", "get").mockReturnValue(100);
    expect(isClipped(el)).toBe(false);
  });

  it("is true once the content overflows", () => {
    const el = document.createElement("span");
    vi.spyOn(el, "scrollWidth", "get").mockReturnValue(220);
    vi.spyOn(el, "clientWidth", "get").mockReturnValue(100);
    expect(isClipped(el)).toBe(true);
  });
});

describe("TruncatedLabel", () => {
  it("renders the full text, letting CSS do the clipping", () => {
    setLayout(220, 100);
    render("A very long element title indeed");
    expect(label().textContent).toBe("A very long element title indeed");
  });

  it("shows the full text through the shared tooltip layer, after its delay", () => {
    setLayout(220, 100);
    render("A very long element title indeed");
    act(() => {
      label().dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS - 200);
    });
    expect(currentTooltip()).toBeNull();
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(currentTooltip()?.textContent).toBe("A very long element title indeed");
  });

  // CON-004 clause 7: the complete string is in the DOM (the clipping is
  // CSS-only), so the label carries no ARIA of its own — only the layer's
  // transient `aria-describedby` points at the popover.
  it("leaves the accessible name to the DOM text, adding no aria-label", () => {
    setLayout(220, 100);
    render("A very long element title indeed");
    act(() => {
      label().dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    expect(label().textContent).toBe("A very long element title indeed");
    expect(label().hasAttribute("aria-label")).toBe(false);
  });

  it("stays silent for a label that is not actually truncated", () => {
    setLayout(80, 100);
    render("Short");
    hover(label());
    expect(currentTooltip()).toBeNull();
    expect(label().hasAttribute("data-tip")).toBe(false);
    expect(label().hasAttribute("aria-label")).toBe(false);
  });

  it("drops the tip again when the label stops being truncated", () => {
    setLayout(220, 100);
    render("A very long element title indeed");
    const el = label();
    act(() => {
      el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    expect(el.hasAttribute("data-tip")).toBe(true);

    // e.g. the user widened the sidebar between two hovers.
    setLayout(80, 400);
    act(() => {
      el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    expect(el.hasAttribute("data-tip")).toBe(false);
    expect(el.hasAttribute("aria-label")).toBe(false);
  });

  it("does not leave a tooltip behind when the row unmounts under the pointer", () => {
    setLayout(220, 100);
    render("A very long element title indeed");
    hover(label());
    expect(currentTooltip()).not.toBeNull();

    // A background refresh replaces the row — no `mouseout` is fired.
    act(() => {
      root.unmount();
    });
    expect(currentTooltip()).toBeNull();
  });
});
