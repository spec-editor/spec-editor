// @vitest-environment jsdom
/**
 * CON-013: `DetailReportRouter` dispatches every one of the four
 * `DetailReportId`s (resolved from a metric card id via
 * `reportForMetricCard`) to the matching report component — verified here
 * by checking each renders its own distinct title (`DETAIL_REPORT_TITLES`)
 * and reaches "Back" through the shared `DetailReportShell`.
 *
 * @implements CON-013
 * @implements CON-014
 */
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { uiText } from "@/config/uiPresentation";
import { invalidateElementList } from "@/mcp/elementList";
import { buildSourceChecklist } from "@/views/sourceChecklistModel";
import { DetailReportRouter } from "../DetailReportRouter";
import { DetailReportHeaderHost } from "../DetailReportShell";
import { DETAIL_REPORT_TITLES, type DetailReportId } from "@/reports/metricReportRouting";

const { mcp, callToolJson } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

function ReportHarness({ reportId, onBack }: { reportId: DetailReportId; onBack: () => void }) {
  const [headerHost, setHeaderHost] = useState<HTMLDivElement | null>(null);
  return <>
    <div ref={setHeaderHost} data-testid="shell-header" />
    <DetailReportHeaderHost.Provider value={headerHost}>
      <DetailReportRouter reportId={reportId} onBack={onBack} />
    </DetailReportHeaderHost.Provider>
  </>;
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function renderReport(reportId: DetailReportId, onBack: () => void) {
  await act(async () => {
    root = createRoot(container);
    root.render(<ReportHarness reportId={reportId} onBack={onBack} />);
  });
  await flush();
}

function click(el: Element) {
  act(() => {
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  });
}

beforeEach(() => {
  // Each test is its own page load: REQ-038's shared
  // `list_all_elements` result is cached until invalidated.
  invalidateElementList();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) =>
    tool === "coverage_divergence"
      ? {
          dead_paths: {},
          confirmed_without_implements: [],
          dangling_implements: [],
          implements_share: {},
        }
      : { elements: [] },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  vi.restoreAllMocks();
});

const ALL_REPORT_IDS: DetailReportId[] = [
  "coverage-report",
  "orphan-elements-report",
  "cross-aspect-report",
  "aspect-breakdown-report",
];

describe.each(ALL_REPORT_IDS)("DetailReportRouter — %s", (reportId) => {
  it(`renders the report titled %s and wires "Back" to onBack`, async () => {
    const onBack = vi.fn();
    await renderReport(reportId, onBack);

    const title = container.querySelector('[data-testid="detail-report-title"]');
    expect(title?.textContent).toBe(DETAIL_REPORT_TITLES[reportId]);
    // @implements SRC-1256 — every detail report starts directly with its body.
    const header = container.querySelector('[data-testid="shell-header"]')!;
    expect(header.contains(title)).toBe(true);
    expect(container.querySelector('[data-testid="detail-report"]')?.firstElementChild?.contains(title)).toBe(false);

    const back = container.querySelector('[data-testid="detail-report-back"]') as HTMLElement;
    expect(back).toBeTruthy();
    expect(header.contains(back)).toBe(true);
    click(back);
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});

/** @implements COM-648 */
describe("DetailReportRouter — COM-648: coverage report mismatch sections", () => {
  it("labels the tested-without-@implements section and links each element", async () => {
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "coverage_divergence"
        ? {
            dead_paths: {},
            confirmed_without_implements: ["REQ-9"],
            dangling_implements: [],
            implements_share: {},
          }
        : { elements: [] },
    );
    const onNavigate = vi.fn();
    await act(async () => {
      root = createRoot(container);
      root.render(<DetailReportRouter reportId="coverage-report" onBack={vi.fn()} onNavigate={onNavigate} />);
    });
    await flush();

    expect(container.textContent).toContain("Tested and confirmed without @implements (1)");
    click(container.querySelector('[data-testid="report-row-REQ-9"]')!);
    expect(onNavigate).toHaveBeenCalledWith("REQ-9");
  });
});

describe("DetailReportRouter — CON-013: every mapping renders a distinct title", () => {
  it("renders four distinct titles across the four report ids", async () => {
    const titles: string[] = [];
    for (const reportId of ALL_REPORT_IDS) {
      await renderReport(reportId, vi.fn());
      titles.push(
        container.querySelector('[data-testid="detail-report-title"]')?.textContent || "",
      );
      act(() => root.unmount());
    }

    expect(new Set(titles).size).toBe(ALL_REPORT_IDS.length);
  });
});

/**
 * CON-013's "zero-value case": every report's underlying data can be
 * empty (0 orphans, 0 cross-aspect links, an empty project). Each report
 * must say so in an explicit, distinct empty-state message rather than
 * falling through to `ErrorBanner` or rendering nothing — `beforeEach`
 * above already resolves `list_all_elements` to `{ elements: [] }` for
 * every test in this file, so this is the same zero-element render the
 * other describes already exercise, just asserting its message this time.
 *
 * @implements CON-013
 */
describe("DetailReportRouter — zero-value case: an explicit empty state, not an error", () => {
  const EMPTY_STATE_MESSAGE: Record<DetailReportId, string> = {
    "coverage-report": "No reviewed, tested or confirmed elements yet.",
    "orphan-elements-report": "No orphan elements — every element has at least one relationship.",
    "cross-aspect-report": "No cross-aspect relationships.",
    "aspect-breakdown-report": "No elements yet.",
  };

  describe.each(ALL_REPORT_IDS)("%s", (reportId) => {
    it("shows its empty-state message and no error banner", async () => {
      await renderReport(reportId, vi.fn());

      expect(container.textContent).toContain(EMPTY_STATE_MESSAGE[reportId]);
      expect(container.querySelector(".error-state")).toBeNull();
      expect(container.textContent).not.toMatch(/failed to load/i);
    });
  });
});

describe("CON-208 status wording names tested and defines tested and confirmed", () => {
  it.each(["dashReviewedTip", "metricsCoverageTip", "graphOnlyUncoveredTip"])("%s", (key) => {
    const tip = uiText(key);
    expect(tip).toContain("tested");
    expect(tip).toContain("Tested means acceptance criteria passed");
    expect(tip).toContain("confirmed means seen working live");
  });
});

/**
 * CON-157: the source card checklist marks an element that covers a point unchanged
 * as ready when it is tested, and shows its delivery stage and N/N passed acceptance.
 *
 * @implements CON-157
 */
describe("source checklist", () => {
  it("tested is ready", () => {
    const checklist = buildSourceChecklist(
      "SRC-1",
      [{ id: "CON-1", title: "Tested element", status: "tested" }],
      {
        "SRC-1": {
          analysis: {
            source_points: { "1": "Point one" },
            document: { point_coverage: [{ point: "1", change: "CON-1" }] },
          },
        },
        "CON-1": { delivery_state: "verifying", acceptance: [{}, {}] },
      },
    );
    const el = checklist.rows[0].elements[0];
    expect(el.state).toBe("ready");
    expect(el.stage).toBe("verifying");
    expect(el.acceptance).toBe("2/2 passed");
    expect(checklist.counts.ready).toBe(1);
    expect(checklist.counts.confirmed).toBe(0);
  });
});
