// @vitest-environment jsdom
/**
 * DOM tests for DeliveryFeatures: single stacked progress bar (CON-171),
 * collapsible on-screen Release grouping, freshness indicator, Recently changed
 * spotlight toggle, and 80×6px segmented stage-time mini-bar (CON-225).
 *
 * @implements CON-225
 * @implements CON-225.render_features_freshness_and_minibar
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliveryFeatures } from "../DeliveryFeatures";
import {
  buildFeatureRows,
  classifyFreshnessTier,
  computeLogSlaFillPct,
  formatCompactAge,
  isSpotlightDimmed,
} from "../featureRows";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { callToolJson, mockMcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mockMcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({
  useMcp: () => mockMcp,
}));

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  sessionStorage.clear();
  callToolJson.mockReset();
  callToolJson.mockResolvedValue({
    lanes: [
      {
        lane: "testing",
        rows: [
          {
            element: "COM-1",
            source: "SRC-1",
            plan: "PLAN-1",
            where_now: { state: "waiting" },
            last_plan_event: null,
            title: "RELEASE 2.0: Core gate",
            tags: ["release-2.0"],
            next_step: "verify",
            question_id: null,
            status: "confirmed",
          },
          {
            element: "COM-2",
            source: "SRC-1",
            plan: "PLAN-1",
            where_now: { state: "waiting" },
            last_plan_event: null,
            title: "RELEASE 2.0: Core gate",
            tags: ["release-2.0"],
            next_step: "verify",
            question_id: null,
            status: "tested",
          },
          {
            element: "COM-3",
            source: "SRC-1",
            plan: "PLAN-1",
            where_now: { state: "waiting" },
            last_plan_event: null,
            title: "RELEASE 2.0: Core gate",
            tags: ["release-2.0"],
            next_step: "claim_task",
            question_id: null,
            status: "reviewed",
          },
        ],
      },
      {
        lane: "coding",
        rows: [
          {
            element: "COM-4",
            source: "SRC-2",
            plan: "PLAN-2",
            where_now: { state: "running" },
            last_plan_event: null,
            title: "2.0.1: Board speed",
            tags: ["release-2.0.1"],
            next_step: "finish_task",
            question_id: null,
            status: "reviewed",
          },
        ],
      },
    ],
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function renderFeatures() {
  await act(async () => {
    root.render(<DeliveryFeatures window="24h" />);
  });
  await act(async () => {
    await Promise.resolve();
  });
}

describe("DeliveryFeatures UI", () => {
  it("renders a single stacked progress bar per feature row (never two <progress> bars)", async () => {
    await renderFeatures();
    expect(container.querySelectorAll("progress")).toHaveLength(0);

    const src1 = container.querySelector('[data-feature="SRC-1"]')!;
    const bars1 = src1.querySelectorAll('[role="progressbar"]');
    expect(bars1).toHaveLength(1);
    expect(src1.querySelector('[data-testid="features-progress"]')?.textContent).toContain("1 of 3");
    expect(src1.querySelector('[data-testid="features-tested"]')?.textContent).toContain("1 tested");
    expect(src1.querySelector('[data-testid="features-progress-confirmed"]')).not.toBeNull();
    expect(src1.querySelector('[data-testid="features-progress-tested"]')).not.toBeNull();

    const src2 = container.querySelector('[data-feature="SRC-2"]')!;
    expect(src2.querySelectorAll('[role="progressbar"]')).toHaveLength(1);
    expect(src2.querySelector('[data-testid="features-progress-confirmed"]')).toBeNull();
    expect(src2.querySelector('[data-testid="features-progress-tested"]')).toBeNull();
  });

  it("groups features into collapsible Release sections when Group by Release is chosen", async () => {
    await renderFeatures();
    expect(container.querySelectorAll('[data-testid="features-release-group"]')).toHaveLength(0);

    const select = container.querySelector('[data-testid="features-group-by"]') as HTMLSelectElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!;
      setter.call(select, "release");
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });

    const groups = Array.from(container.querySelectorAll('[data-testid="features-release-group"]'));
    expect(groups.map((g) => g.getAttribute("data-release"))).toEqual(["Release 2.0", "Release 2.0.1"]);
    expect(container.querySelectorAll('[data-testid="features-row"]')).toHaveLength(2);

    // Collapse Release 2.0 group
    await act(async () => {
      (groups[0] as HTMLElement).click();
    });
    expect(container.querySelectorAll('[data-testid="features-row"]')).toHaveLength(1);
    expect(container.querySelector('[data-feature="SRC-1"]')).toBeNull();
    expect(container.querySelector('[data-feature="SRC-2"]')).not.toBeNull();
  });

  it("notifies parent when a feature row is reordered", async () => {
    const onReorder = vi.fn();
    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "read_element") {
        return { aspect: "sources", element_type: "source", title: "Source", derived_from: [], attributes: {} };
      }
      if (tool === "write_element") return {};
      return {
        lanes: [
          {
            lane: "coding",
            rows: [
              { element: "COM-1", source: "SRC-1", plan: "PLAN-1", where_now: { state: "waiting" }, last_plan_event: null, title: "First", tags: [], next_step: "verify", question_id: null, status: "reviewed" },
              { element: "COM-2", source: "SRC-2", plan: "PLAN-2", where_now: { state: "running" }, last_plan_event: null, title: "Second", tags: [], next_step: "finish_task", question_id: null, status: "reviewed" },
            ],
          },
        ],
      };
    });
    await act(async () => {
      root.render(<DeliveryFeatures window="24h" onReorder={onReorder} />);
    });
    await vi.waitFor(() => expect(container.querySelector('[data-feature="SRC-2"]')).not.toBeNull());
    const second = container.querySelector('[data-feature="SRC-2"]')!;
    await act(async () => {
      (second.querySelector('[data-testid="features-menu-raise"]') as HTMLButtonElement).click();
    });
    await vi.waitFor(() => expect(onReorder).toHaveBeenCalledWith("SRC-2"));
  });

  it("shows only approved feature sources and excludes sourceless, bug, technical and check rows", async () => {
    callToolJson.mockResolvedValue({
      lanes: [
        {
          lane: "coding",
          rows: [
            { element: "COM-1", source: "SRC-1", source_kind: "feature", owner_approved: true, plan: "PLAN-1", where_now: { state: "running" }, last_plan_event: null, title: "Feature one", next_step: "finish_task", question_id: null, status: "reviewed" },
            { element: "COM-2", source: "SRC-2", source_kind: "bug", owner_approved: true, plan: "PLAN-2", where_now: { state: "waiting" }, last_plan_event: null, title: "Bug two", next_step: "claim_task", question_id: null, status: "reviewed" },
            { element: "COM-3", source: "SRC-3", source_kind: "technical", owner_approved: true, plan: "PLAN-3", where_now: { state: "waiting" }, last_plan_event: null, title: "Tech three", next_step: "claim_task", question_id: null, status: "reviewed" },
            { element: "COM-4", source: "SRC-4", source_kind: "check", owner_approved: true, plan: "PLAN-4", where_now: { state: "waiting" }, last_plan_event: null, title: "Check four", next_step: "claim_task", question_id: null, status: "reviewed" },
            { element: "KPI-001", source: null, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: "KPI metric", next_step: null, question_id: null, status: "draft" },
            { element: "delivery-coordinator", source: null, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: "Coordinator", next_step: null, question_id: null, status: "draft" },
            { element: "breaker:PLAN-1", source: null, plan: null, where_now: { state: "waiting" }, last_plan_event: null, title: "Breaker", next_step: null, question_id: null, status: "draft" },
          ],
        },
        {
          lane: "analysis",
          rows: [
            { element: "SRC-5", source: "SRC-5", source_kind: "feature", owner_approved: false, plan: null, where_now: { state: "phase", phase: "incoming" }, last_plan_event: null, title: "Draft feature", next_step: "analyse", question_id: null, status: "draft" },
          ],
        },
      ],
    });
    await renderFeatures();
    const featureIds = Array.from(container.querySelectorAll('[data-testid="features-row"]')).map((el) => el.getAttribute("data-feature"));
    expect(featureIds).toEqual(["SRC-1"]);
    const backlogItems = Array.from(container.querySelectorAll('[data-testid="features-backlog-item"]')).map((el) => el.textContent);
    expect(backlogItems).toHaveLength(1);
    expect(backlogItems[0]).toContain("SRC-5");
  });

  // @implements CON-225
  // @implements CON-225.render_features_freshness_and_minibar
  it("features freshness spotlight and segmented stage-time mini-bar", async () => {
    // 1. Unit tests for buildFeatureRows freshness metadata, SLA fill, and segmented stage durations.
    expect(classifyFreshnessTier(300)).toBe("fresh");
    expect(classifyFreshnessTier(1800)).toBe("neutral");
    expect(classifyFreshnessTier(14400)).toBe("warm");
    expect(classifyFreshnessTier(50000)).toBe("stale");
    expect(classifyFreshnessTier(null)).toBeNull();
    expect(formatCompactAge(45)).toBe("45s");
    expect(formatCompactAge(300)).toBe("5m");
    expect(formatCompactAge(14400)).toBe("4h");

    // Logarithmic SLA fill scales monotonically against lane SLA (testing 1h > coding 4h > owner 24h).
    expect(computeLogSlaFillPct(1800, "testing")).toBeGreaterThan(computeLogSlaFillPct(1800, "coding"));
    expect(computeLogSlaFillPct(1800, "coding")).toBeGreaterThan(computeLogSlaFillPct(1800, "owner"));
    expect(computeLogSlaFillPct(14400, "coding")).toBe(100);
    expect(isSpotlightDimmed(300, "15m")).toBe(false);
    expect(isSpotlightDimmed(1800, "15m")).toBe(true);
    expect(isSpotlightDimmed(1800, "1h")).toBe(false);

    const payloadLanes = [
      {
        lane: "coding",
        rows: [
          {
            element: "COM-FRESH",
            source: "SRC-FRESH",
            source_kind: "feature",
            owner_approved: true,
            plan: "PLAN-FRESH",
            where_now: { state: "running" },
            last_plan_event: null,
            title: "Fresh mover feature",
            next_step: "finish_task",
            question_id: null,
            status: "reviewed",
            flow_budget: {
              stage: "coding",
              time_in_stage_s: 300,
              prev_stage: "Analysis",
              stage_durations_s: { analysis: 600, coding: 1200, testing: 600, devops: 0 },
            },
          },
          {
            element: "COM-WARM",
            source: "SRC-WARM",
            source_kind: "feature",
            owner_approved: true,
            plan: "PLAN-WARM",
            where_now: { state: "waiting" },
            last_plan_event: null,
            title: "Warm active-only feature",
            next_step: "claim_task",
            question_id: null,
            status: "reviewed",
            flow_budget: {
              stage: "coding",
              time_in_stage_s: 14400,
              prev_stage: "Planned",
            },
          },
        ],
      },
      {
        lane: "testing",
        rows: [
          {
            element: "COM-STALE",
            source: "SRC-STALE",
            source_kind: "feature",
            owner_approved: true,
            plan: "PLAN-STALE",
            where_now: { state: "waiting" },
            last_plan_event: null,
            title: "Stale verification feature",
            next_step: "verify",
            question_id: null,
            status: "reviewed",
            flow_budget: {
              stage: "testing",
              time_in_stage_s: 90000,
            },
          },
        ],
      },
    ];

    const computedRows = buildFeatureRows(payloadLanes);
    const freshMeta = computedRows.find((r) => r.id === "SRC-FRESH")!;
    expect(freshMeta.freshnessTier).toBe("fresh");
    expect(freshMeta.timeInStageS).toBe(300);
    expect(freshMeta.freshnessAge).toBe("5m");
    expect(freshMeta.previousStage).toBe("Analysis");
    expect(freshMeta.hasStageDurations).toBe(true);
    expect(freshMeta.stageDurations).toEqual({ analysis: 600, coding: 1200, testing: 600, devops: 0 });
    expect(freshMeta.activeMiniBarStage).toBe("coding");

    const warmMeta = computedRows.find((r) => r.id === "SRC-WARM")!;
    expect(warmMeta.freshnessTier).toBe("warm");
    expect(warmMeta.hasStageDurations).toBe(false);
    expect(warmMeta.stageDurations).toEqual({ analysis: 0, coding: 14400, testing: 0, devops: 0 });
    expect(warmMeta.activeMiniBarStage).toBe("coding");

    const staleMeta = computedRows.find((r) => r.id === "SRC-STALE")!;
    expect(staleMeta.freshnessTier).toBe("stale");
    expect(staleMeta.freshnessAge).toBe("1d");
    expect(staleMeta.activeMiniBarStage).toBe("testing");

    // 2. DOM tests for DeliveryFeatures freshness accent + dot, spotlight toggle, and 80×6px mini-bar.
    callToolJson.mockResolvedValue({ lanes: payloadLanes });
    await renderFeatures();

    // Spotlight toggle options: Off | 15m | 1h | 24h (Off active by default).
    const toggle = container.querySelector('[data-testid="features-spotlight-toggle"]')!;
    expect(toggle).not.toBeNull();
    const toggleButtons = Array.from(toggle.querySelectorAll("button"));
    expect(toggleButtons.map((b) => b.textContent)).toEqual(["Off", "15m", "1h", "24h"]);
    expect(toggle.querySelector('[data-testid="features-spotlight-off"]')?.getAttribute("aria-pressed")).toBe("true");

    const freshRow = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-FRESH"]')!;
    const warmRow = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-WARM"]')!;
    const staleRow = container.querySelector<HTMLTableRowElement>('[data-feature="SRC-STALE"]')!;

    // Freshness left-border accents and <15m breathing dot.
    expect(freshRow.getAttribute("data-freshness")).toBe("fresh");
    expect((freshRow.querySelector('[data-testid="features-rank"]') as HTMLElement).style.borderLeft).toContain("3px solid");
    expect(freshRow.querySelector('[data-testid="features-freshness-dot"]')?.textContent).toBe("• 5m");

    expect(warmRow.getAttribute("data-freshness")).toBe("warm");
    expect(warmRow.querySelector('[data-testid="features-freshness-dot"]')).toBeNull();

    expect(staleRow.getAttribute("data-freshness")).toBe("stale");
    expect(staleRow.querySelector('[data-testid="features-freshness-dot"]')).toBeNull();

    // 80×6px segmented stage-time mini-bar (E18): proportional segments when stage durations exist,
    // graceful active-stage fallback when only time_in_stage_s exists, pulsing tip on active stage.
    const freshMiniBar = freshRow.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(freshMiniBar).not.toBeNull();
    expect(freshMiniBar.style.width).toBe("80px");
    expect(freshMiniBar.style.height).toBe("6px");
    expect(freshMiniBar.getAttribute("data-fallback")).toBeNull();
    expect((freshMiniBar.querySelector('[data-testid="features-stage-segment-analysis"]') as HTMLElement).style.width).toBe("25%");
    expect((freshMiniBar.querySelector('[data-testid="features-stage-segment-coding"]') as HTMLElement).style.width).toBe("50%");
    expect((freshMiniBar.querySelector('[data-testid="features-stage-segment-testing"]') as HTMLElement).style.width).toBe("25%");
    expect(freshMiniBar.querySelector('[data-testid="features-stage-segment-devops"]')).toBeNull();
    expect(freshMiniBar.querySelector('[data-testid="features-stage-minibar-tip"]')?.getAttribute("data-stage")).toBe("coding");

    const warmMiniBar = warmRow.querySelector<HTMLElement>('[data-testid="features-stage-minibar"]')!;
    expect(warmMiniBar.style.width).toBe("80px");
    expect(warmMiniBar.style.height).toBe("6px");
    expect(warmMiniBar.getAttribute("data-fallback")).toBe("true");
    expect(warmMiniBar.querySelector('[data-testid="features-stage-segment-coding"]')).not.toBeNull();
    expect(warmMiniBar.querySelector('[data-testid="features-stage-minibar-tip"]')?.getAttribute("data-stage")).toBe("coding");

    // Spotlight 15m: freshRow (5m) stays full contrast with mover pill; warmRow (4h) and staleRow (25h) dim to 0.35.
    await act(async () => {
      (toggle.querySelector('[data-testid="features-spotlight-15m"]') as HTMLButtonElement).click();
    });
    expect(freshRow.style.opacity).toBe("");
    expect(freshRow.querySelector('[data-testid="features-mover-pill"]')?.textContent).toBe("from Analysis · 5m");
    expect(warmRow.style.opacity).toBe("0.35");
    expect(warmRow.querySelector('[data-testid="features-mover-pill"]')).toBeNull();
    expect(staleRow.style.opacity).toBe("0.35");

    // Spotlight 24h: freshRow (5m) and warmRow (4h) stay full contrast with mover pills; staleRow (25h) dims to 0.35.
    await act(async () => {
      (toggle.querySelector('[data-testid="features-spotlight-24h"]') as HTMLButtonElement).click();
    });
    expect(freshRow.style.opacity).toBe("");
    expect(warmRow.style.opacity).toBe("");
    expect(warmRow.querySelector('[data-testid="features-mover-pill"]')?.textContent).toBe("from Planned · 4h");
    expect(staleRow.style.opacity).toBe("0.35");

    // Spotlight Off: restores all rows to full contrast and hides mover pills.
    await act(async () => {
      (toggle.querySelector('[data-testid="features-spotlight-off"]') as HTMLButtonElement).click();
    });
    expect(freshRow.style.opacity).toBe("");
    expect(warmRow.style.opacity).toBe("");
    expect(staleRow.style.opacity).toBe("");
    expect(freshRow.querySelector('[data-testid="features-mover-pill"]')).toBeNull();
  });
});
