// @vitest-environment jsdom
/**
 * @implements COM-580
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { QuestionText } from "../QuestionText";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("QuestionText", () => {
  it("inbox question identifiers render as links", () => {
    const container = document.createElement("div");
    const root = createRoot(container);
    const open = vi.fn();
    const known = new Set(["COM-220", "SRC-BUG-179", "PLAN-COM-220-b677db32", "Q-0793", "MOD-1", "REQ-010"]);
    act(() => {
      root.render(
        <QuestionText
          text="See COM-220, SRC-BUG-179, PLAN-COM-220-b677db32, Q-0793, MOD-1, REQ-010 and COM-999"
          resolve={(id) => (known.has(id) ? () => open(id) : null)}
        />,
      );
    });
    const links = [...container.querySelectorAll('[data-testid="element-link"]')];
    expect(links.map((a) => a.textContent)).toEqual([...known]);
    act(() => (links[3] as HTMLElement).click());
    expect(open).toHaveBeenCalledWith("Q-0793");
    expect(container.textContent).toContain("COM-999");
    expect(container.querySelector('[data-element-id="COM-999"]')).toBeNull();
    act(() => root.unmount());
  });
});
