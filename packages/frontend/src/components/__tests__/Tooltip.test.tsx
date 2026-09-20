// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { computeTooltipPosition, TOOLTIP_DELAY_MS, TooltipLayer } from "../Tooltip";

// Required for React's `act()` to run synchronously (and without its
// "not configured to support act" warning) outside of a testing-library
// wrapper — this file renders directly via `react-dom/client`.
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let button: HTMLButtonElement;

beforeEach(() => {
  vi.useFakeTimers();
  container = document.createElement("div");
  document.body.appendChild(container);
  button = document.createElement("button");
  button.setAttribute("data-tip", "Click to do the thing.");
  button.textContent = "Do it";
  document.body.appendChild(button);
  act(() => {
    root = createRoot(container);
    root.render(<TooltipLayer />);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
  button.remove();
  vi.useRealTimers();
});

function currentTooltip(): HTMLElement | null {
  return document.querySelector(".ui-tooltip");
}

describe("TooltipLayer — delay", () => {
  it("does not show a tooltip before TOOLTIP_DELAY_MS has elapsed", () => {
    act(() => {
      button.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS - 200);
    });
    expect(currentTooltip()).toBeNull();
  });

  it("shows the target's data-tip text once TOOLTIP_DELAY_MS has elapsed", () => {
    act(() => {
      button.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS);
    });
    const tip = currentTooltip();
    expect(tip).not.toBeNull();
    expect(tip?.textContent).toBe("Click to do the thing.");
    expect(tip?.getAttribute("role")).toBe("tooltip");
    // The hovered element gets aria-describedby pointing at the popover.
    expect(button.getAttribute("aria-describedby")).toBe(tip?.id);
  });

  it("shows on focus too, after the same delay", () => {
    act(() => {
      button.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS - 1);
    });
    expect(currentTooltip()).toBeNull();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(currentTooltip()).not.toBeNull();
  });
});

describe("TooltipLayer — hiding", () => {
  function showTooltip() {
    act(() => {
      button.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS);
    });
    expect(currentTooltip()).not.toBeNull();
  }

  it("hides immediately on mouseout, and does not come back on its own", () => {
    showTooltip();

    act(() => {
      button.dispatchEvent(
        new MouseEvent("mouseout", { bubbles: true, relatedTarget: document.body }),
      );
    });
    expect(currentTooltip()).toBeNull();
    expect(button.hasAttribute("aria-describedby")).toBe(false);

    // No stray pending timer resurrects it.
    act(() => {
      vi.advanceTimersByTime(TOOLTIP_DELAY_MS * 2);
    });
    expect(currentTooltip()).toBeNull();
  });

  it("hides immediately on Escape", () => {
    showTooltip();
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(currentTooltip()).toBeNull();
  });

  it("hides immediately on scroll", () => {
    showTooltip();
    act(() => {
      document.dispatchEvent(new Event("scroll", { bubbles: true }));
    });
    expect(currentTooltip()).toBeNull();
  });

  it("hides immediately on mousedown (e.g. clicking the control)", () => {
    showTooltip();
    act(() => {
      button.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    });
    expect(currentTooltip()).toBeNull();
  });
});

describe("computeTooltipPosition", () => {
  const viewport = { width: 1000, height: 800 };

  it("places the tooltip below the target when there is room", () => {
    const target = { top: 100, left: 400, width: 80, height: 30 };
    const pos = computeTooltipPosition(target, { width: 200, height: 40 }, viewport);
    expect(pos.placement).toBe("below");
    expect(pos.top).toBeGreaterThan(target.top + target.height);
  });

  it("flips above the target when there is no room below but there is above", () => {
    const target = { top: 780, left: 400, width: 80, height: 30 }; // hard against the bottom edge
    const pos = computeTooltipPosition(target, { width: 200, height: 40 }, viewport);
    expect(pos.placement).toBe("above");
    expect(pos.top).toBeLessThan(target.top);
  });

  it("clamps left so the tooltip never runs off either edge", () => {
    const nearLeftEdge = computeTooltipPosition(
      { top: 100, left: 0, width: 20, height: 20 },
      { width: 300, height: 40 },
      viewport,
    );
    expect(nearLeftEdge.left).toBeGreaterThanOrEqual(0);

    const nearRightEdge = computeTooltipPosition(
      { top: 100, left: 990, width: 20, height: 20 },
      { width: 300, height: 40 },
      viewport,
    );
    expect(nearRightEdge.left + 300).toBeLessThanOrEqual(viewport.width);
  });
});
