// @vitest-environment jsdom
/**
 * CON-014: the shared "Back" control of every detail report — visible,
 * focusable, activating on click, Enter and Space, carrying an accessible
 * name, and returning through history back when the drill-down pushed a
 * history entry (so the control and the plain back gesture share one path),
 * falling back to the explicit navigate-to-SCR-006 callback when it did not.
 *
 * @implements CON-014
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BackToDashboard } from "../BackToDashboard";
import { pushReportHistoryEntry } from "@/reports/reportHistory";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

function render(onBack: () => void) {
  act(() => {
    root = createRoot(container);
    root.render(<BackToDashboard onBack={onBack} />);
  });
  return container.querySelector('[data-testid="detail-report-back"]') as HTMLButtonElement;
}

function click(el: Element) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function keydown(el: Element, key: string) {
  act(() => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

beforeEach(() => {
  window.history.replaceState(null, "");
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
});

describe("BackToDashboard (CON-014)", () => {
  it("is a focusable button with an accessible name and the CON-014 marker", () => {
    const back = render(vi.fn());

    expect(back.tagName).toBe("BUTTON");
    expect(back.getAttribute("aria-label")).toBe("Back to Metrics Dashboard");
    expect(back.getAttribute("data-spec-id")).toBe("CON-014");
    expect(back.textContent).toContain("Back");

    back.focus();
    expect(document.activeElement).toBe(back);
  });

  it("falls back to the explicit navigation to SCR-006 when no report history entry exists", () => {
    const onBack = vi.fn();
    const historyBack = vi.spyOn(window.history, "back").mockImplementation(() => {});
    const back = render(onBack);

    click(back);
    keydown(back, "Enter");
    keydown(back, " ");

    expect(onBack).toHaveBeenCalledTimes(3);
    expect(historyBack).not.toHaveBeenCalled();
  });

  it("performs history back — the same return path as the browser back gesture — when the drill-down pushed an entry", () => {
    const onBack = vi.fn();
    const historyBack = vi.spyOn(window.history, "back").mockImplementation(() => {});
    pushReportHistoryEntry("coverage-report");
    const back = render(onBack);

    click(back);
    expect(historyBack).toHaveBeenCalledTimes(1);

    keydown(back, "Enter");
    keydown(back, " ");
    expect(historyBack).toHaveBeenCalledTimes(3);
    // Never both: the pop is what closes the report.
    expect(onBack).not.toHaveBeenCalled();
  });

  it("prevents the default action of Enter/Space so the browser neither double-activates nor scrolls", () => {
    const back = render(vi.fn());

    const space = new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true });
    act(() => {
      back.dispatchEvent(space);
    });

    expect(space.defaultPrevented).toBe(true);
  });
});
