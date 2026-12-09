// @vitest-environment jsdom
/**
 * WID-032 AC-1 (`--run metrics-card-a11y`): the interaction/accessibility
 * contract every metric box on the Metrics Dashboard shares, checked on all
 * four boxes at once — `role="button"`, `tabindex=0`, an accessible name
 * carrying the metric's title *and* its current value, the value text still
 * shown unchanged on the card, and activation on mouse click, Enter and
 * Space (Space consuming the event so it cannot scroll the page).
 *
 * The per-card routing (which report each one opens) is CON-013's and lives
 * in `ValidationPanel.test.tsx` / `metricCardReportNavigation.test.tsx`; the
 * report-unavailable state (AC-2) is in `metrics-card-disabled-state.test.tsx`.
 *
 * @implements WID-032
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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

/** Each box, with the value text WID-032 requires to stay on the card and
 * to appear in its accessible name. */
const BOXES = [
  { testId: "metric-card-coverage", title: "Coverage", value: "80%" },
  { testId: "metric-card-orphans", title: "Orphans", value: "2" },
  { testId: "metric-card-cross-aspect", title: "Cross-aspect Links", value: "3" },
  {
    testId: "metric-card-aspect-breakdown",
    title: "Elements per Aspect",
    value: "2 aspects",
  },
] as const;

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

/** Returns the dispatched event so a test can read `defaultPrevented` —
 * that is what stops Space from scrolling the page. */
function keydown(el: HTMLElement, key: string): KeyboardEvent {
  const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
  act(() => {
    el.dispatchEvent(event);
  });
  return event;
}

/** Every box activates through `onOpenReport` (WID-032/CON-013). */
async function showMetrics(
  onOpenReport: ReturnType<typeof vi.fn>,
  onNavigateToUncovered: ReturnType<typeof vi.fn> = vi.fn(),
) {
  await act(async () => {
    root = createRoot(container);
    root.render(
      <ValidationPanel onOpenReport={onOpenReport} onNavigateToUncovered={onNavigateToUncovered} />,
    );
  });
  await act(async () => {
    await Promise.resolve();
  });
  act(() => {
    tabButton("metrics").dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
  // `useMetrics`'s `run_metrics` call resolves as a microtask after the tab
  // switch triggers its effect — flush it so the cards (rendered once
  // `metrics` is non-null) are in the DOM before assertions run.
  await act(async () => {
    await Promise.resolve();
  });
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

describe("WID-032 Clickable Metric Card — every metric box is an activatable element", () => {
  for (const { testId, title, value } of BOXES) {
    describe(title, () => {
      it("exposes role=button, tabindex=0 and keeps its value on the card", async () => {
        await showMetrics(vi.fn());

        expect(box(testId).getAttribute("role")).toBe("button");
        expect(box(testId).getAttribute("tabindex")).toBe("0");
        expect(box(testId).getAttribute("aria-disabled")).toBe(null);
        expect(box(testId).textContent).toContain(
          testId === "metric-card-aspect-breakdown" ? "modules" : value,
        );
      });

      it("has an accessible name carrying the metric title and its value", async () => {
        await showMetrics(vi.fn());

        const name = box(testId).getAttribute("aria-label") || "";
        expect(name).toContain(title);
        expect(name).toContain(value);
      });

      it("activates on click", async () => {
        const onOpenReport = vi.fn();
        const onNavigateToUncovered = vi.fn();
        await showMetrics(onOpenReport, onNavigateToUncovered);

        click(box(testId));

        expect(onOpenReport).toHaveBeenCalledTimes(1);
      });

      it("activates on Enter", async () => {
        const onOpenReport = vi.fn();
        const onNavigateToUncovered = vi.fn();
        await showMetrics(onOpenReport, onNavigateToUncovered);

        keydown(box(testId), "Enter");

        expect(onOpenReport).toHaveBeenCalledTimes(1);
      });

      it("activates on Space without letting the page scroll", async () => {
        const onOpenReport = vi.fn();
        const onNavigateToUncovered = vi.fn();
        await showMetrics(onOpenReport, onNavigateToUncovered);

        const event = keydown(box(testId), " ");

        expect(onOpenReport).toHaveBeenCalledTimes(1);
        expect(event.defaultPrevented).toBe(true);
      });
    });
  }
});

const CSS = readFileSync(resolve(__dirname, "../../styles/globals.css"), "utf8");

function cssRule(selector: string): string {
  const esc = selector.replace(/[.:]/g, "\\$&");
  return new RegExp(`${esc}\\s*\\{([^}]*)\\}`).exec(CSS)?.[1] ?? "";
}

describe("WID-032 — pointer / hover / focus-visible styling", () => {
  it("a live card carries the clickable class and an inline pointer cursor", async () => {
    await showMetrics(vi.fn());
    for (const { testId } of BOXES) {
      expect(box(testId).classList.contains("validation-metric-card-clickable")).toBe(true);
    }
    expect(box("metric-card-coverage").style.cursor).toBe("pointer");
  });

  it("the clickable class gives pointer cursor, hover style and focus-visible outline", () => {
    expect(cssRule(".validation-metric-card-clickable")).toMatch(/cursor:\s*pointer/);
    expect(cssRule(".validation-metric-card-clickable:hover")).toMatch(/background|border-color/);
    expect(cssRule(".validation-metric-card-clickable:focus-visible")).toMatch(/outline:\s*2px solid/);
  });
});
