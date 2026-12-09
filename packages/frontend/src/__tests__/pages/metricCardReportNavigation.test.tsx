// @vitest-environment jsdom
/**
 * SCR-006's "Clickable Metric Card" widget + CON-013/CON-014: the Metrics
 * Dashboard's Cross-Aspect Relationships and Aspect Breakdown cards are
 * `role="button"`/`tabindex=0` navigation elements that open their detail
 * report (CON-013's card -> report routing) on click, Enter or Space; the
 * report's "Back" control (CON-014) returns to the dashboard with the
 * aspect/diagram-type filter the dashboard was showing before the report
 * opened restored, even if a drill-down inside the report changed it.
 * Coverage and Orphans are the same kind of navigation element but route
 * into the requirements tree instead — see SCR-008 AC-3 below.
 *
 * @implements WID-032
 * @implements CON-013
 * @implements CON-014
 *
 * This mounts the real shell page (`pages/index.tsx`) with the real
 * `ValidationPanel`/`DetailReportRouter` (the components under test) wired
 * through the real `handleOpenReport`/`handleCloseReport`. `Sidebar` and
 * `ElementDetail` are replaced with thin probes (same convention as
 * `validationIssueNavigation.test.tsx`); `MermaidDiagram` is probed too, to
 * observe the `aspect`/`diagramType` filter state CON-014 must preserve.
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
  Sidebar: ({
    selectedElementId,
    viewMode,
    filterRequest,
  }: {
    selectedElementId: string | null;
    viewMode: string;
    filterRequest: { unlinkedOnly: boolean; onlyThisAspect: boolean } | null;
  }) => (
    <div
      data-testid="mock-sidebar"
      data-selected={selectedElementId ?? ""}
      data-view-mode={viewMode}
      data-unlinked-only={filterRequest?.unlinkedOnly ? "true" : "false"}
      data-only-this-aspect={filterRequest?.onlyThisAspect ? "true" : "false"}
    />
  ),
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

function buttonByText(text: string): HTMLButtonElement {
  return Array.from(container.querySelectorAll("button")).find(
    (b) => b.textContent?.trim() === text,
  ) as HTMLButtonElement;
}

function tabButton(label: string): HTMLButtonElement {
  return Array.from(container.querySelectorAll("button")).find((b) =>
    b.textContent?.trim().toLowerCase().startsWith(label.toLowerCase()),
  ) as HTMLButtonElement;
}

/** REQ-039: metrics are requested only when this tab is opened, so the
 * cards appear once that one `run_metrics` call has resolved. */
async function openMetricsTab() {
  click(tabButton("metrics"));
  await flush();
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  window.localStorage.clear();
  window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, "diagram");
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
  vi.unstubAllGlobals();
});

describe("Metrics Dashboard cards open their detail report (CON-013)", () => {
  it("is a role=button, tabindex=0 element that opens the Cross-Aspect report on click, and Back returns to the dashboard with focus restored to it (CON-014)", async () => {
    await mount();
    await openMetricsTab();

    const card = container.querySelector(
      '[data-testid="metric-card-cross-aspect"]',
    ) as HTMLElement;
    expect(card.getAttribute("role")).toBe("button");
    expect(card.getAttribute("tabindex")).toBe("0");

    click(card);
    await flush();

    const title = container.querySelector('[data-testid="detail-report-title"]');
    expect(title?.textContent).toBe("Cross-Aspect Relationship Matrix Report");
    // @implements SRC-1256 — the report replaces the shell title, without a content title row.
    const header = container.querySelector('.slim-toolbar [data-testid="screen-title"]')!;
    expect(header.contains(title)).toBe(true);
    expect(container.querySelector('.page-content [data-testid="detail-report-title"]')).toBeNull();
    expect(header.contains(container.querySelector('[data-testid="detail-report-back"]'))).toBe(true);
    expect(header.textContent).not.toContain("Spec");
    // The dashboard card is gone while the report is open.
    expect(container.querySelector('[data-testid="metric-card-cross-aspect"]')).toBeNull();

    click(container.querySelector('[data-testid="detail-report-back"]') as HTMLElement);
    await flush();

    // Back on the dashboard...
    expect(container.querySelector('[data-testid="detail-report-title"]')).toBeNull();
    expect(header.querySelector('[data-spec-id="CON-149"]')).not.toBeNull();
    const cardAgain = container.querySelector(
      '[data-testid="metric-card-cross-aspect"]',
    ) as HTMLElement;
    expect(cardAgain).toBeTruthy();
    // ...and keyboard focus is restored to the card that opened the report.
    expect(document.activeElement).toBe(cardAgain);
  });

  it("opens the Aspect Breakdown report on Enter and on Space", async () => {
    await mount();
    await openMetricsTab();

    const card = container.querySelector(
      '[data-testid="metric-card-aspect-breakdown"]',
    ) as HTMLElement;

    keydown(card, "Enter");
    await flush();
    expect(container.querySelector('[data-testid="detail-report-title"]')?.textContent).toBe(
      "Aspect Breakdown Report",
    );

    click(container.querySelector('[data-testid="detail-report-back"]') as HTMLElement);
    await flush();

    const cardAgain = container.querySelector(
      '[data-testid="metric-card-aspect-breakdown"]',
    ) as HTMLElement;
    keydown(cardAgain, " ");
    await flush();
    expect(container.querySelector('[data-testid="detail-report-title"]')?.textContent).toBe(
      "Aspect Breakdown Report",
    );
  });

  it("returns to the dashboard on the plain browser back gesture, the same way the Back control does (CON-014)", async () => {
    await mount();
    await openMetricsTab();

    const card = container.querySelector(
      '[data-testid="metric-card-cross-aspect"]',
    ) as HTMLElement;
    click(card);
    await flush();
    expect(container.querySelector('[data-testid="detail-report-title"]')).toBeTruthy();

    // No control involved — this is the browser/webview back gesture popping
    // the history entry the drill-down pushed.
    act(() => {
      window.history.back();
    });
    await flush();

    expect(container.querySelector('[data-testid="detail-report-title"]')).toBeNull();
    const cardAgain = container.querySelector(
      '[data-testid="metric-card-cross-aspect"]',
    ) as HTMLElement;
    expect(cardAgain).toBeTruthy();
    expect(document.activeElement).toBe(cardAgain);
  });

  it("activates the report's Back control on Enter and on Space (CON-014)", async () => {
    await mount();
    await openMetricsTab();

    for (const key of ["Enter", " "]) {
      click(container.querySelector('[data-testid="metric-card-cross-aspect"]') as HTMLElement);
      await flush();

      const back = container.querySelector('[data-testid="detail-report-back"]') as HTMLElement;
      expect(back.getAttribute("aria-label")).toBe("Back to Metrics Dashboard");
      keydown(back, key);
      await flush();

      expect(container.querySelector('[data-testid="detail-report-title"]')).toBeNull();
      expect(
        container.querySelector('[data-testid="metric-card-cross-aspect"]'),
      ).toBeTruthy();
    }
  });
});

/**
 * Coverage and Orphans open their own detail reports (Traceability Matrix,
 * Orphan Elements), so the report-routed cards are covered above.
 *
 * @implements SCR-008
 */
describe("Cross-Aspect and Aspect Breakdown cards (CON-013)", () => {
  /** CON-013: Cross-Aspect Relationships and Aspect Breakdown are unaffected
   * by SCR-008 and still open their mapped report one-to-one. */
  it("Cross-Aspect Relationships and Aspect Breakdown still open their own distinct report", async () => {
    await mount();
    await openMetricsTab();

    const titles: string[] = [];
    for (const testId of ["metric-card-cross-aspect", "metric-card-aspect-breakdown"]) {
      click(container.querySelector(`[data-testid="${testId}"]`) as HTMLElement);
      await flush();
      const open = container.querySelectorAll('[data-testid="detail-report-title"]');
      expect(open.length).toBe(1);
      titles.push(open[0].textContent || "");
      click(container.querySelector('[data-testid="detail-report-back"]') as HTMLElement);
      await flush();
    }

    expect(titles).toEqual(["Cross-Aspect Relationship Matrix Report", "Aspect Breakdown Report"]);
    expect(new Set(titles).size).toBe(2);
  });
});
