// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ElementTicker } from "../ElementTicker";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
const onSelect = vi.fn();
const writeText = vi.fn().mockResolvedValue(undefined);

function button(): HTMLButtonElement {
  return container.querySelector('[data-testid="element-link"]') as HTMLButtonElement;
}

beforeEach(() => {
  onSelect.mockClear();
  writeText.mockClear();
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<ElementTicker id="WID-110" title="Ticker" onSelect={onSelect} />));
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("ElementTicker", () => {
  // @implements WID-110
  it("ticker click calls onSelect", () => {
    const b = button();
    expect(b.textContent).toBe("WID-110");
    expect(b.getAttribute("data-tip")).toContain("Ticker");
    act(() => b.click());
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith("WID-110");
  });

  // @implements CON-109
  it("ticker keyboard Enter opens", () => {
    const b = button();
    expect(b.tagName).toBe("BUTTON");
    expect(b.tabIndex).toBe(0);
    b.focus();
    expect(document.activeElement).toBe(b);
    act(() => {
      b.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect).toHaveBeenCalledWith("WID-110");
  });

  // @implements CON-110
  it.each([["ctrlKey"], ["metaKey"]])("ticker ctrl click copies id (%s)", (key) => {
    const b = button();
    expect(b.getAttribute("data-tip")).toContain("Ticker");
    expect(b.getAttribute("data-tip")).toContain("Ctrl/Cmd+click");
    act(() => {
      b.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, [key]: true }));
    });
    expect(writeText).toHaveBeenCalledWith("WID-110");
    expect(onSelect).not.toHaveBeenCalled();
  });
});
