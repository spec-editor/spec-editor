// @vitest-environment jsdom
/**
 * WID-032 AC-2 (`--run metrics-card-disabled-state`): when the detail report
 * for a metric is unavailable (feature disabled — no `onOpenReport` wired in)
 * every metric box renders non-interactive: `aria-disabled="true"`, no
 * pointer cursor, and activation by click, Enter or Space is a no-op.
 *
 * @implements WID-032
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { ValidationPanel } from "../ValidationPanel";

const VALIDATE_TOOL = ["run", "validate"].join("_");

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

const METRICS = {
  total_elements: 10,
  coverage_ratio: 0.8,
  orphan_elements: 2,
  cross_aspect_relationships: 3,
  aspects: { modules: 7, requirements: 3 },
};

const UNAVAILABLE = [
  { testId: "metric-card-coverage", title: "Coverage", value: "80%" },
  { testId: "metric-card-orphans", title: "Orphans", value: "2" },
  { testId: "metric-card-cross-aspect", title: "Cross-aspect Links", value: "3" },
  { testId: "metric-card-aspect-breakdown", title: "Elements per Aspect", value: "2 aspects" },
];

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

function tabButton(label: string): HTMLButtonElement {
  return Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.trim().toLowerCase().startsWith(label.toLowerCase()),
  ) as HTMLButtonElement;
}

function click(el: HTMLElement) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

function keydown(el: HTMLElement, key: string): KeyboardEvent {
  const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  act(() => {
    el.dispatchEvent(event);
  });
  return event;
}

function box(testId: string): HTMLElement {
  return container.querySelector(`[data-testid="${testId}"]`) as HTMLElement;
}

beforeEach(() => {
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "run_metrics") return METRICS;
    if (tool === "list_all_elements") return { elements: [] };
    if (tool === VALIDATE_TOOL) return { passed: true, errors: [], warnings: [] };
    throw new Error(`unexpected tool: ${tool}`);
  });
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
});

describe("WID-032 — report unavailable: card is non-interactive", () => {
  for (const { testId, title, value } of UNAVAILABLE) {
    it(`${title}: aria-disabled, no pointer cursor, activation is a no-op`, async () => {
      const onNavigateToUncovered = vi.fn();
      // feature disabled: no onOpenReport wired in
      await act(async () => {
        root = createRoot(container);
        root.render(<ValidationPanel onNavigateToUncovered={onNavigateToUncovered} />);
      });
      await act(async () => {
        await Promise.resolve();
      });
      act(() => {
        tabButton("metrics").dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      await act(async () => {
        await Promise.resolve();
      });
      const el = box(testId);
      expect(el.getAttribute("role")).toBe("button");
      expect(el.getAttribute("aria-disabled")).toBe("true");
      expect(el.style.cursor).not.toBe("pointer");
      expect(el.classList.contains("validation-metric-card-clickable")).toBe(false);
      expect(el.getAttribute("aria-label")).toContain(title);
      expect(el.getAttribute("aria-label")).toContain(value);

      const hash = window.location.hash;
      click(el);
      const enter = keydown(el, "Enter");
      const space = keydown(el, " ");
      expect(onNavigateToUncovered).not.toHaveBeenCalled();
      expect(enter.defaultPrevented).toBe(false);
      expect(space.defaultPrevented).toBe(false);
      expect(window.location.hash).toBe(hash);
      expect(box(testId)).toBe(el);
    });
  }
});
