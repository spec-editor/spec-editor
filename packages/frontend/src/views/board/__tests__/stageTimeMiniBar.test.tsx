// @vitest-environment jsdom
/**
 * Deterministic unit and DOM tests for CON-222.render_stage_time_minibar:
 * stacked horizontal stage-time mini-bar across analysis | coding | testing | devops,
 * active-stage fallback when only time_in_stage_s is present, and pulsing tip on
 * the active stage.
 *
 * @implements CON-222
 * @implements CON-222.render_stage_time_minibar
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliveryFeatures } from "../DeliveryFeatures";
import {
  buildFeatureRows,
  computeLogSlaFillPct,
  type FeatureSourceRow,
} from "../featureRows";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { callToolJson, mockMcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mockMcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mockMcp,
}));

const FIXED_NOW = new Date("2026-12-22T12:00:00.000Z");

function makeSourceRow(element: string, overrides: Partial<FeatureSourceRow> = {}): FeatureSourceRow {
  return {
    element,
    source: "SRC-1",
    source_kind: "feature",
    owner_approved: true,
    plan: "PLAN-1",
    where_now: { state: "running" },
    last_plan_event: null,
    title: "Sample feature",
    next_step: "finish_task",
    question_id: null,
    status: "reviewed",
    ...overrides,
  };
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  sessionStorage.clear();
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

// @implements CON-222
// @implements CON-222.render_stage_time_minibar
describe("CON-222.render_stage_time_minibar", () => {
  it("renders a stacked horizontal bar across analysis | coding | testing | devops when stage durations are present", async () => {
    const lanes = [
      {
        lane: "testing",
        rows: [
          makeSourceRow("COM-STACKED", {
            source: "SRC-STACKED",
            title: "Multi-stage feature",
            flow_budget: {
              stage: "testing",
              time_in_stage_s: 600,
              stage_durations_s: {
                analysis: 300,
                coding: 900,
                testing: 600,
                devops: 200,
              },
            },
          }),
        ],
      },
    ];

    const [featureRow] = buildFeatureRows(lanes, FIXED_NOW);
    expect(featureRow.hasStageDurations).toBe(true);
    expect(featureRow.stageDurations).toEqual({
      analysis: 300,
      coding: 900,
      testing: 600,
      devops: 200,
    });
    expect(featureRow.timeInStageS).toBe(600);
    expect(featureRow.activeMiniBarStage).toBe("testing");

    callToolJson.mockResolvedValue({ lanes });
    await act(async () => {
      root.render(<DeliveryFeatures window="7d" />);
    });
    await act(async () => {
      await Promise.resolve();
    });

    const tr = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-STACKED"]')!;
    expect(tr).not.toBeNull();
    const bar = tr.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(bar).not.toBeNull();
    expect(bar.getAttribute("data-spec-id")).toBe("CON-222");
    expect(bar.getAttribute("data-fallback")).toBeNull();
    expect(bar.getAttribute("data-active-stage")).toBe("testing");

    const segments = Array.from(bar.querySelectorAll<HTMLElement>(".features-stage-minibar-segment"));
    expect(segments.map((s) => s.getAttribute("data-stage"))).toEqual([
      "analysis",
      "coding",
      "testing",
      "devops",
    ]);
    expect(segments.map((s) => s.style.width)).toEqual(["15%", "45%", "30%", "10%"]);
  });

  it("falls back to the active stage bar when only time_in_stage_s is present", async () => {
    const lanes = [
      {
        lane: "coding",
        rows: [
          makeSourceRow("COM-FALLBACK", {
            source: "SRC-FALLBACK",
            title: "Active-stage fallback feature",
            flow_budget: {
              stage: "coding",
              time_in_stage_s: 1800,
            },
          }),
        ],
      },
      {
        lane: "analysis",
        rows: [
          makeSourceRow("SRC-ZERO", {
            source: "SRC-ZERO",
            title: "Zero-second active stage feature",
            time_in_stage_s: 0,
          }),
        ],
      },
    ];

    const computed = buildFeatureRows(lanes, FIXED_NOW);
    const codingRow = computed.find((r) => r.id === "SRC-FALLBACK")!;
    expect(codingRow.hasStageDurations).toBe(false);
    expect(codingRow.timeInStageS).toBe(1800);
    expect(codingRow.activeMiniBarStage).toBe("coding");
    expect(codingRow.stageDurations).toEqual({
      analysis: 0,
      coding: 1800,
      testing: 0,
      devops: 0,
    });

    const zeroRow = computed.find((r) => r.id === "SRC-ZERO")!;
    expect(zeroRow.hasStageDurations).toBe(false);
    expect(zeroRow.timeInStageS).toBe(0);
    expect(zeroRow.activeMiniBarStage).toBe("analysis");

    callToolJson.mockResolvedValue({ lanes });
    await act(async () => {
      root.render(<DeliveryFeatures window="7d" />);
    });
    await act(async () => {
      await Promise.resolve();
    });

    const fallbackTr = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-FALLBACK"]')!;
    const fallbackBar = fallbackTr.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(fallbackBar.getAttribute("data-spec-id")).toBe("CON-222");
    expect(fallbackBar.getAttribute("data-fallback")).toBe("true");
    expect(fallbackBar.getAttribute("data-active-stage")).toBe("coding");

    const fallbackSegments = Array.from(
      fallbackBar.querySelectorAll<HTMLElement>(".features-stage-minibar-segment"),
    );
    expect(fallbackSegments).toHaveLength(1);
    expect(fallbackSegments[0].getAttribute("data-stage")).toBe("coding");
    expect(fallbackSegments[0].getAttribute("data-active")).toBe("true");
    const expectedPct = Math.max(12, computeLogSlaFillPct(1800, "coding"));
    expect(parseFloat(fallbackSegments[0].style.width)).toBeCloseTo(expectedPct, 4);

    const zeroTr = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-ZERO"]')!;
    const zeroBar = zeroTr.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(zeroBar.getAttribute("data-fallback")).toBe("true");
    const zeroSeg = zeroBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-analysis"]')!;
    expect(zeroSeg).not.toBeNull();
    expect(zeroSeg.style.width).toBe("12%");
  });

  it("marks only the active stage with a pulsing tip across stacked, newly-entered, fallback, and done states", async () => {
    const lanes = [
      {
        lane: "testing",
        rows: [
          makeSourceRow("COM-ACTIVE-SEG", {
            source: "SRC-ACTIVE-SEG",
            flow_budget: {
              stage: "testing",
              time_in_stage_s: 300,
              stage_durations_s: { analysis: 400, coding: 800, testing: 300, devops: 0 },
            },
          }),
        ],
      },
      {
        lane: "devops",
        rows: [
          makeSourceRow("COM-NEW-STAGE", {
            source: "SRC-NEW-STAGE",
            flow_budget: {
              stage: "deploy",
              time_in_stage_s: 0,
              stage_durations_s: { analysis: 300, coding: 600, testing: 300, devops: 0 },
            },
          }),
        ],
      },
      {
        lane: "coding",
        rows: [
          makeSourceRow("COM-FALLBACK-TIP", {
            source: "SRC-FALLBACK-TIP",
            flow_budget: {
              stage: "coding",
              time_in_stage_s: 900,
            },
          }),
        ],
      },
      {
        lane: "devops",
        rows: [
          makeSourceRow("COM-DONE", {
            source: "SRC-DONE",
            status: "confirmed",
            confirmed_at: "2026-01-15T12:00:00.000Z",
            stage_durations_s: { analysis: 200, coding: 500, testing: 200, devops: 100 },
          }),
        ],
      },
    ];

    const rows = buildFeatureRows(lanes, FIXED_NOW);
    const byId = Object.fromEntries(rows.map((r) => [r.id, r]));

    callToolJson.mockResolvedValue({ lanes });
    await act(async () => {
      root.render(<DeliveryFeatures window="7d" />);
    });
    await act(async () => {
      await Promise.resolve();
    });

    // Switch Show filter to "all" so both open and completed rows render in the table deterministically.
    const showSelect = container.querySelector<HTMLSelectElement>('[data-testid="features-show"]')!;
    expect(showSelect).not.toBeNull();
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!;
      setter.call(showSelect, "all");
      showSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });

    // 1. Stacked bar with non-zero active segment: tip sits inside the active testing segment only.
    const activeSegCase = container.querySelector<HTMLElement>('[data-feature="SRC-ACTIVE-SEG"]')!;
    const activeTips = activeSegCase.querySelectorAll<HTMLElement>('[data-testid="features-stage-minibar-tip"]');
    expect(activeTips).toHaveLength(1);
    expect(activeTips[0].getAttribute("data-stage")).toBe("testing");
    expect(activeTips[0].className).toContain("features-stage-minibar-tip");
    expect(activeTips[0].parentElement?.getAttribute("data-stage")).toBe("testing");
    expect(activeTips[0].parentElement?.getAttribute("data-active")).toBe("true");
    expect(
      activeSegCase.querySelector('[data-testid="features-stage-segment-coding"]')?.getAttribute("data-active"),
    ).toBeNull();

    // 2. Stacked bar where the active stage (devops) just started at 0s: trailing pulsing tip still marks devops.
    const newStageCase = container.querySelector<HTMLElement>('[data-feature="SRC-NEW-STAGE"]')!;
    const newStageTips = newStageCase.querySelectorAll<HTMLElement>('[data-testid="features-stage-minibar-tip"]');
    expect(newStageTips).toHaveLength(1);
    expect(newStageTips[0].getAttribute("data-stage")).toBe("devops");

    // 3. Fallback bar (only time_in_stage_s): pulsing tip marks the active coding segment.
    const fallbackCase = container.querySelector<HTMLElement>('[data-feature="SRC-FALLBACK-TIP"]')!;
    const fallbackTips = fallbackCase.querySelectorAll<HTMLElement>('[data-testid="features-stage-minibar-tip"]');
    expect(fallbackTips).toHaveLength(1);
    expect(fallbackTips[0].getAttribute("data-stage")).toBe("coding");
    expect(fallbackTips[0].parentElement?.getAttribute("data-stage")).toBe("coding");

    // 4. Done feature: no active stage and no pulsing tip.
    const doneCase = container.querySelector<HTMLElement>('[data-feature="SRC-DONE"]')!;
    expect(doneCase).not.toBeNull();
    expect(byId["SRC-DONE"].done).toBe(true);
    expect(byId["SRC-DONE"].activeMiniBarStage).toBeNull();
    expect(doneCase.querySelectorAll('[data-testid="features-stage-minibar-tip"]')).toHaveLength(0);
    expect(doneCase.querySelectorAll('[data-active="true"]')).toHaveLength(0);
  });
});
