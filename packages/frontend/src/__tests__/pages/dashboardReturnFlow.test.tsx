// @vitest-environment jsdom
/**
 * CON-014 — the return flow from a detail report back to the Metrics
 * Dashboard on SCR-006, exercised for all four metric cards and for every
 * return path the constraint names:
 *
 *   - the report's visible "Back" affordance, activated by click, Enter and
 *     Space (its own keyboard-reachability contract is unit-tested in
 *     `components/reports/__tests__/BackToDashboard.test.tsx`);
 *   - the plain browser/webview back gesture (history back).
 *
 * On return the metrics panel is open again (its cards are on screen) and
 * keyboard focus is on the very card that was activated. The aspect and
 * diagram-type filter snapshot is not asserted here: the Mermaid diagram no
 * longer renders in the shell page (STE-018), so no filter is observable.
 *
 * @implements CON-014
 *
 * This mounts the real shell page with the real
 * `ValidationPanel`/`DetailReportRouter` behind it (same probe convention as
 * `metricCardReportNavigation.test.tsx`, which covers the card → report
 * routing itself): `Sidebar`/`ElementDetail` are
 * inert.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { invalidateElementList } from "@/mcp/elementList";
import { registerSpecSection } from "@/shell/specSection";
import { VIEW_MODE_STORAGE_KEY } from "@/components/ViewSwitcher";
import Home from "@/pages/index";

const { mcp, callToolJson, listTools } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  const listTools = vi.fn();
  return {
    callToolJson,
    listTools,
    mcp: { initialize: vi.fn(async () => {}), callToolJson, listTools },
  };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => {} }));
vi.mock("@/components/MermaidDiagram", () => ({
  MermaidDiagram: ({ aspect, diagramType }: { aspect: string | null; diagramType: string }) => (
    <div data-testid="mock-diagram" data-aspect={aspect ?? ""} data-diagram-type={diagramType} />
  ),
}));
vi.mock("@/components/sidebar/Sidebar", () => ({
  Sidebar: () => <div data-testid="mock-sidebar" />,
}));
vi.mock("@/components/ElementDetail", () => ({
  ElementDetail: ({ elementId }: { elementId: string }) => (
    <div data-testid="mock-detail" data-element-id={elementId} />
  ),
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

registerSpecSection();

const REQ = { id: "REQ-001", aspect: "requirements", title: "Req One" };
const DES = { id: "DES-001", aspect: "design", title: "Des One" };
const ELEMENTS = [
  { ...REQ, relationships: { traces_to: [{ role: "traces_to", target: DES.id }] } },
  DES,
];

/** CON-013's report-routed cards and the report each one opens — the return
 * flow has to hold for both of them, not just the first. Coverage and
 * Orphans are excluded here: SCR-008 AC-3 routes them into the requirements
 * tree instead of a detail report (see `metricCardReportNavigation.test.tsx`). */
const CARDS = [
  { testId: "metric-card-cross-aspect", title: "Cross-Aspect Relationship Matrix Report" },
  { testId: "metric-card-aspect-breakdown", title: "Aspect Breakdown Report" },
];

let container: HTMLDivElement;
let root: Root | undefined;

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
  });
}

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<Home />);
  });
  await flush();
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

function reportTitle(): string | null {
  return container.querySelector('[data-testid="detail-report-title"]')?.textContent ?? null;
}

function backControl(): HTMLElement {
  return container.querySelector('[data-testid="detail-report-back"]') as HTMLElement;
}

function cardEl(testId: string): HTMLElement {
  return container.querySelector(`[data-testid="${testId}"]`) as HTMLElement;
}

/** REQ-039: the cards only exist once this tab's one `run_metrics` call has
 * resolved. */
async function openMetricsTab() {
  click(
    Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "Metrics",
    ) as HTMLButtonElement,
  );
  await flush();
}

beforeEach(() => {
  invalidateElementList();
  window.localStorage.clear();
  window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, "diagram");
  // Each test is its own page load: drop the "a report is open" marker a
  // previous test's drill-down may have left on the current history entry.
  // REQ-193: the root opens Inbox, so the address names the stored view.
  window.history.replaceState(null, "", "/?view=diagram");

  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") {
      return {
        aspects: [
          { name: "requirements", title: "Requirements" },
          { name: "design", title: "Design" },
        ],
      };
    }
    if (tool === "list_questions") return { questions: [] };
    if (tool === "list_all_elements") return { elements: ELEMENTS };
    if (tool === "run_metrics") {
      return {
        total_elements: 2,
        coverage_ratio: 1,
        orphan_elements: 0,
        cross_aspect_relationships: 1,
        aspects: { requirements: 1, design: 1 },
      };
    }
    return {};
  });
  listTools.mockReset();
  listTools.mockResolvedValue([{ name: "write_element" }]);

  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
});

describe.each(CARDS)("return from $title to the dashboard (CON-014)", ({ testId, title }) => {
  /** The four return paths CON-014 names, all of which must land on the
   * restored dashboard: the "Back" affordance on click/Enter/Space, and the
   * plain browser/webview back gesture with no control involved at all. */
  const RETURNS: { name: string; go: () => void }[] = [
    { name: "the Back control (click)", go: () => click(backControl()) },
    { name: "the Back control (Enter)", go: () => keydown(backControl(), "Enter") },
    { name: "the Back control (Space)", go: () => keydown(backControl(), " ") },
    {
      name: "the browser back gesture",
      go: () =>
        act(() => {
          window.history.back();
        }),
    },
  ];

  it.each(RETURNS)(
    "restores the dashboard — metrics panel open, focus on the card — via $name",
    async ({ go }) => {
      await mount();
        await openMetricsTab();

      // Activate the card from the keyboard, the way CON-014's "the metric
      // card that was activated" is meant to be reached.
      const card = cardEl(testId);
      expect(card).toBeTruthy();
      card.focus();
      expect(document.activeElement).toBe(card);
      keydown(card, "Enter");
      await flush();

      expect(reportTitle()).toBe(title);
      // A visible Back affordance is part of every report (CON-014).
      expect(backControl()).toBeTruthy();

      go();
      await flush();

      // Back on the dashboard, with the report gone...
      expect(reportTitle()).toBeNull();
      // ...the metrics panel open (the cards are what that tab renders)...
      const cardAgain = cardEl(testId);
      expect(cardAgain).toBeTruthy();
      // All four metric cards are always on the dashboard (Coverage/Orphans
      // route into the tree, not a report — SCR-008 AC-3 — but they're still
      // rendered here).
      for (const id of ["coverage", "orphans", "cross-aspect", "aspect-breakdown"]) {
        expect(cardEl(`metric-card-${id}`), id).toBeTruthy();
      }
      // ...and keyboard focus back on the card that was activated.
      expect(document.activeElement).toBe(cardAgain);
    },
  );

  it("re-opens the same report from the restored card, so the return leaves it fully usable", async () => {
    await mount();
    await openMetricsTab();

    click(cardEl(testId));
    await flush();
    expect(reportTitle()).toBe(title);

    click(backControl());
    await flush();

    // The restored card is a live control again, not a leftover rendering.
    keydown(cardEl(testId), " ");
    await flush();
    expect(reportTitle()).toBe(title);
  });
});
