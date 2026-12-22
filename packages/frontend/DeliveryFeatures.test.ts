// @vitest-environment jsdom
/**
 * @implements CON-222 — Features row segmented stage-time mini-bar with active-stage fallback and pulsing tip.
 * @implements CON-222.render_stage_time_minibar
 */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";

const { mockCallToolJson, mockMcpClient } = vi.hoisted(() => {
  const mockCallToolJson = vi.fn();
  return { mockCallToolJson, mockMcpClient: { callToolJson: mockCallToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mockMcpClient }));

import { DeliveryFeatures } from "./src/views/board/DeliveryFeatures";
import { buildFeatureRows } from "./src/views/board/featureRows";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// @implements CON-222
// @implements CON-222.render_stage_time_minibar
it("segmented stage-time mini-bar", async () => {
  const lanes = [
    {
      lane: "testing",
      rows: [
        {
          element: "COM-STACKED",
          source: "SRC-STACKED",
          source_kind: "feature",
          owner_approved: true,
          plan: "PLAN-STACKED",
          where_now: { state: "running" },
          last_plan_event: null,
          title: "Stacked multi-stage feature",
          next_step: "verify",
          question_id: null,
          status: "reviewed",
          flow_budget: {
            stage: "testing",
            time_in_stage_s: 600,
            stage_durations_s: { analysis: 300, coding: 900, testing: 600, devops: 200 },
          },
        },
      ],
    },
    {
      lane: "coding",
      rows: [
        {
          element: "COM-FALLBACK",
          source: "SRC-FALLBACK",
          source_kind: "feature",
          owner_approved: true,
          plan: "PLAN-FALLBACK",
          where_now: { state: "waiting" },
          last_plan_event: null,
          title: "Fallback active-stage-only feature",
          next_step: "claim_task",
          question_id: null,
          status: "reviewed",
          flow_budget: {
            stage: "coding",
            time_in_stage_s: 1800,
          },
        },
      ],
    },
  ];

  // 1. buildFeatureRows propagates explicit stage durations and active time_in_stage_s fallback.
  const computed = buildFeatureRows(lanes);
  const stackedMeta = computed.find((r) => r.id === "SRC-STACKED")!;
  expect(stackedMeta.hasStageDurations).toBe(true);
  expect(stackedMeta.stageDurations).toEqual({ analysis: 300, coding: 900, testing: 600, devops: 200 });
  expect(stackedMeta.timeInStageS).toBe(600);
  expect(stackedMeta.activeMiniBarStage).toBe("testing");

  const fallbackMeta = computed.find((r) => r.id === "SRC-FALLBACK")!;
  expect(fallbackMeta.hasStageDurations).toBe(false);
  expect(fallbackMeta.stageDurations).toEqual({ analysis: 0, coding: 1800, testing: 0, devops: 0 });
  expect(fallbackMeta.timeInStageS).toBe(1800);
  expect(fallbackMeta.activeMiniBarStage).toBe("coding");

  // 2. DeliveryFeatures renders stacked horizontal bar, active-stage fallback, and pulsing tip.
  mockCallToolJson.mockReset();
  mockCallToolJson.mockResolvedValue({ lanes });

  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);

  try {
    await act(async () => {
      root.render(createElement(DeliveryFeatures, { window: "7d" }));
    });
    await act(async () => {
      await Promise.resolve();
    });

    const stackedRow = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-STACKED"]')!;
    expect(stackedRow).not.toBeNull();
    const stackedBar = stackedRow.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(stackedBar).not.toBeNull();
    expect(stackedBar.getAttribute("data-spec-id")).toBe("CON-222");
    expect(stackedBar.getAttribute("data-fallback")).toBeNull();
    expect(stackedBar.getAttribute("data-active-stage")).toBe("testing");

    const analysisSeg = stackedBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-analysis"]')!;
    const codingSeg = stackedBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-coding"]')!;
    const testingSeg = stackedBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-testing"]')!;
    const devopsSeg = stackedBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-devops"]')!;
    expect(analysisSeg.style.width).toBe("15%");
    expect(codingSeg.style.width).toBe("45%");
    expect(testingSeg.style.width).toBe("30%");
    expect(devopsSeg.style.width).toBe("10%");
    expect(testingSeg.getAttribute("data-active")).toBe("true");
    expect(testingSeg.className).toContain("features-stage-minibar-segment--active");

    const stackedTip = stackedBar.querySelector<HTMLElement>('[data-testid="features-stage-minibar-tip"]')!;
    expect(stackedTip).not.toBeNull();
    expect(stackedTip.getAttribute("data-stage")).toBe("testing");
    expect(stackedTip.className).toContain("features-stage-minibar-tip");

    const fallbackRow = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-FALLBACK"]')!;
    expect(fallbackRow).not.toBeNull();
    const fallbackBar = fallbackRow.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(fallbackBar).not.toBeNull();
    expect(fallbackBar.getAttribute("data-spec-id")).toBe("CON-222");
    expect(fallbackBar.getAttribute("data-fallback")).toBe("true");
    expect(fallbackBar.getAttribute("data-active-stage")).toBe("coding");

    const fallbackCodingSeg = fallbackBar.querySelector<HTMLElement>('[data-testid="features-stage-segment-coding"]')!;
    expect(fallbackCodingSeg).not.toBeNull();
    expect(fallbackCodingSeg.getAttribute("data-active")).toBe("true");
    expect(parseFloat(fallbackCodingSeg.style.width)).toBeGreaterThan(0);
    expect(fallbackBar.querySelector('[data-testid="features-stage-segment-analysis"]')).toBeNull();
    expect(fallbackBar.querySelector('[data-testid="features-stage-segment-testing"]')).toBeNull();
    expect(fallbackBar.querySelector('[data-testid="features-stage-segment-devops"]')).toBeNull();

    const fallbackTip = fallbackBar.querySelector<HTMLElement>('[data-testid="features-stage-minibar-tip"]')!;
    expect(fallbackTip).not.toBeNull();
    expect(fallbackTip.getAttribute("data-stage")).toBe("coding");
    expect(fallbackTip.className).toContain("features-stage-minibar-tip");
  } finally {
    act(() => root.unmount());
    container.remove();
  }
});
