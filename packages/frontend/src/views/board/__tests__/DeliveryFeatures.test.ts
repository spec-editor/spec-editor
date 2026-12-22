// @vitest-environment jsdom
/**
 * @implements CON-170 — drop elements without a source, read source_kind, show approved feature sources only.
 * @implements CON-171 — stage, progress, where now and waits for of a Features row.
 * @implements CON-173 — filters, source-kind tabs, milestone alignment and the Done today fold.
 * @implements CON-173.filter_delivery_sources
 * @implements CON-174 — the Backlog.
 * @implements WID-165 — Burndown tab in Design × Dynamic × Delivery for 14-day release burndown and Convergence KPI.
 * @implements WID-165.render_delivery_burndown
 */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

const { mockCallToolJson, mockMcpClient } = vi.hoisted(() => {
  const mockCallToolJson = vi.fn();
  return { mockCallToolJson, mockMcpClient: { callToolJson: mockCallToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mockMcpClient }));
vi.mock("@/views/interaction/InteractionView", () => ({ InteractionView: () => null, RunInteractionView: () => null }));
vi.mock("@/views/RunImageView", () => ({ RunImageView: () => null }));

import { writeOwnerAttrs } from "../ownerRank";
import { uiText } from "@/config/uiPresentation";
import {
  buildFeatureRows,
  deriveReleaseGroup,
  filterDeliverySources,
  groupFeaturesByRelease,
  splitFeatures,
  DEFAULT_FILTERS,
  DELIVERY_SOURCE_KIND_TABS,
  UNASSIGNED_RELEASE,
} from "../featureRows";
import { pathChain } from "../pathChain";
import { whereNowLabel } from "../DeliveryBoard";
import { DeliveryTabView } from "../DeliveryTabView";
import { getAllViews } from "@/shell/registry";
import { registerSpecSection } from "@/shell/specSection";
import { registerTimelineSection } from "@/shell/timelineSection";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const row = (element: string, over: Record<string, unknown> = {}) => ({
  element, source: "SRC-1", plan: null, where_now: { state: "waiting" }, last_plan_event: null, next_step: "claim_task", question_id: null, ...over,
});

const LANES = [
  { lane: "coding", rows: [row("A", { where_now: { state: "waiting", blocked_by: ["X", "Y"] } })] },
  { lane: "testing", rows: [row("B", { status: "confirmed" }), row("C", { status: "confirmed" }), row("H", { acceptance_target: false })] },
  { lane: "analysis", rows: [row("SRC-1", { title: "Feature one" })] },
];

describe("DeliveryFeatures", () => {
  it("stage progress where now waits for", () => {
    const [f] = buildFeatureRows(LANES as never);
    expect(f.stage).toBe("Analysis");
    const [g] = buildFeatureRows(LANES.slice(0, 2) as never);
    expect(g.stage).toBe("Coding");
    expect(`${g.confirmed} of ${g.total}`).toBe("2 of 3");
    expect(g.whereNow).toBe(whereNowLabel({ state: "waiting", blocked_by: ["X", "Y"] }, ["A", "SRC-1", null]));
    expect(g.waitsFor).toBe(2);
  });

  it("tested stage and progress", () => {
    const lanes = [{ lane: "testing", rows: [row("A", { status: "confirmed" }), row("B", { status: "tested" }), row("C", { status: "tested" })] }];
    const rows = buildFeatureRows(lanes as never);
    const [f] = rows;
    expect(f.stage).toBe("Tested");
    expect(f.confirmed).toBe(1);
    expect(f.tested).toBe(2);
    expect(f.total).toBe(3);
    const chain = pathChain(f, rows);
    expect(chain.steps.find((s) => s.key === "Tested")?.label).toBe("Tested");
    expect(chain.steps.find((s) => s.key === "Tested")?.state).toBe("running");
    expect(splitFeatures(rows, { ...DEFAULT_FILTERS, stage: "Tested" }).table).toHaveLength(1);
    expect(splitFeatures(rows, { ...DEFAULT_FILTERS, stage: "Coding" }).table).toHaveLength(0);
  });

  it("filters and folds done today", () => {
    const now = new Date();
    const rows = buildFeatureRows([
      { lane: "testing", rows: [row("D", { source: "SRC-BUG-2", status: "confirmed", confirmed_at: now.toISOString() }), row("E", { source: "SRC-3" }), row("F", { source: "SRC-4", owner_approved: false })] },
    ] as never, now);
    const s = splitFeatures(rows, { show: "all", type: "all", search: "", stage: "all" });
    expect(s.doneToday.map((r) => r.id)).toEqual(["SRC-BUG-2"]);
    expect(s.table.map((r) => r.id)).toEqual(["SRC-3"]);
    expect(s.backlog.map((r) => r.id)).toEqual(["SRC-4"]);
    expect(splitFeatures(rows, { show: "all", type: "bug", search: "", stage: "all" }).table).toEqual([]);
    expect(splitFeatures(rows, { show: "open", type: "all", search: "src-3", stage: "all" }).table).toHaveLength(1);
  });

  it("features tab only feature sources and no sourceless", () => {
    const lanes = [
      {
        lane: "coding",
        rows: [
          row("COM-F1", { source: "SRC-F1", source_kind: "feature", title: "Approved feature", owner_approved: true }),
          row("COM-B1", { source: "SRC-B1", source_kind: "bug", title: "Bug with non-BUG id" }),
          row("COM-B2", { source: "SRC-BUG-9", title: "Bug by prefix" }),
          row("COM-T1", { source: "SRC-T1", source_kind: "technical", title: "Operator technical task" }),
          row("COM-C1", { source: "SRC-C1", source_kind: "check", title: "Model consistency check" }),
          row("SRC-C2", { source: "SRC-C2", title: "Confirmed source SRC-1 has open elements COM-1" }),
          // Elements without a source must be dropped completely.
          row("KPI-001", { source: null, title: "KPI metric" }),
          row("delivery-coordinator", { source: null, title: "Delivery coordinator agent" }),
          row("breaker:PLAN-COM-1-abcd", { source: "", title: "Circuit breaker" }),
          row("REQ-999", { source: undefined, title: "Standalone requirement" }),
        ],
      },
      {
        lane: "owner",
        rows: [
          { element: null, source: null, plan: null, where_now: { state: "question", question_id: "Q-1" }, last_plan_event: null, title: null, next_step: "answer_question", question_id: "Q-1" },
        ],
      },
      {
        lane: "analysis",
        rows: [
          row("SRC-F2", { source: "SRC-F2", source_kind: "feature", title: "Unapproved feature", owner_approved: false }),
          row("SRC-C3", { source: "SRC-C3", source_kind: "check", title: "Unapproved check", owner_approved: false }),
        ],
      },
    ];

    const rows = buildFeatureRows(lanes as never);
    const ids = rows.map((r) => r.id);
    // Sourceless elements (KPI, agent, breaker, standalone) never become rows.
    expect(ids).not.toContain("KPI-001");
    expect(ids).not.toContain("delivery-coordinator");
    expect(ids).not.toContain("breaker:PLAN-COM-1-abcd");
    expect(ids).not.toContain("REQ-999");

    // source_kind supplied by delivery_board is preserved on each grouped source row.
    const kindById = Object.fromEntries(rows.map((r) => [r.id, r.sourceKind]));
    expect(kindById).toEqual({
      "SRC-F1": "feature",
      "SRC-B1": "bug",
      "SRC-BUG-9": "bug",
      "SRC-T1": "technical",
      "SRC-C1": "check",
      "SRC-C2": "check",
      "SRC-F2": "feature",
      "SRC-C3": "check",
    });

    // Default Features tab view shows approved feature sources only (and unapproved features only in Backlog).
    expect(DEFAULT_FILTERS.type).toBe("feature");
    const split = splitFeatures(rows);
    expect(split.table.map((r) => r.id)).toEqual(["SRC-F1"]);
    expect(split.backlog.map((r) => r.id)).toEqual(["SRC-F2"]);
    expect(split.doneToday).toEqual([]);
  });

  // @implements CON-173
  // @implements CON-173.filter_delivery_sources
  it("delivery view kind tabs or filters", async () => {
    expect(DELIVERY_SOURCE_KIND_TABS.map((t) => ({ id: t.id, kind: t.kind }))).toEqual([
      { id: "features", kind: "feature" },
      { id: "bugs", kind: "bug" },
      { id: "technical", kind: "technical" },
      { id: "checks", kind: "check" },
    ]);

    const allRows = [
      row("COM-F1", { source: "SRC-F1", source_kind: "feature", title: "Feature M2", milestones: ["M-2.0"] }),
      row("COM-F2", { source: "SRC-F2", source_kind: "feature", title: "Feature next", milestones: ["M-2.1"] }),
      row("COM-B1", { source: "SRC-BUG-1", source_kind: "bug", title: "Bug M2", milestones: ["M-2.0"] }),
      row("COM-B2", { source: "SRC-BUG-2", source_kind: "bug", title: "Bug next", milestones: ["M-2.1"] }),
      row("COM-T1", { source: "SRC-TECH-1", source_kind: "technical", title: "Technical M2", milestones: ["M-2.0"] }),
      row("COM-C1", { source: "SRC-CHK-1", source_kind: "check", title: "Check next", milestones: ["M-2.1"] }),
      row("KPI-001", { source: null, title: "Sourceless KPI" }),
      row("M-2.0", { source: "M-2.0", element_type: "milestone", title: "Release 2.0" }),
    ];

    const grouped = buildFeatureRows([{ lane: "coding", rows: allRows }] as never);
    expect(filterDeliverySources(grouped).table.map((r) => r.id)).toEqual(["SRC-F1", "SRC-F2"]);
    expect(filterDeliverySources(grouped, { type: "bug" }).table.map((r) => r.id)).toEqual(["SRC-BUG-1", "SRC-BUG-2"]);
    expect(filterDeliverySources(grouped, { type: "technical" }).table.map((r) => r.id)).toEqual(["SRC-TECH-1"]);
    expect(filterDeliverySources(grouped, { type: "check" }).table.map((r) => r.id)).toEqual(["SRC-CHK-1"]);
    expect(filterDeliverySources(grouped, { type: "feature", milestone: "M-2.0" }).table.map((r) => r.id)).toEqual(["SRC-F1"]);
    expect(filterDeliverySources(grouped, { type: "bug", milestone: "M-2.0" }).table.map((r) => r.id)).toEqual(["SRC-BUG-1"]);
    expect(filterDeliverySources(grouped, { type: "check", milestone: "M-2.0" }).table).toEqual([]);

    const milestones = [
      { id: "M-2.0", title: "Release 2.0", kind: "release", target: "2026-12-31" },
      { id: "M-2.1", title: "Release 2.1", kind: "release", target: "2027-03-31" },
    ];
    const m20Rows = allRows.filter((r) => Array.isArray((r as { milestones?: string[] }).milestones) && (r as { milestones?: string[] }).milestones!.includes("M-2.0"));

    mockCallToolJson.mockReset();
    mockCallToolJson.mockImplementation(async (tool: string, args: { milestone_id?: string } = {}) => {
      if (tool === "delivery_board") {
        if (args.milestone_id === "M-2.0") {
          return {
            available: true,
            window: "7d",
            milestones,
            milestone: {
              id: "M-2.0",
              title: "Release 2.0",
              ready: 1,
              total: 3,
              progress: "1 of 3 ready",
              summary: "1 of 3 ready",
              main_blocker: { element: "COM-B1", title: "Bug M2", reason: "open question Q-1" },
            },
            lanes: [{ lane: "coding", count: m20Rows.length, rows: m20Rows }],
          };
        }
        return {
          available: true,
          window: "7d",
          milestones,
          lanes: [{ lane: "coding", count: allRows.length, rows: allRows }],
        };
      }
      return {};
    });

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const flush = async () => {
      await act(async () => {
        await Promise.resolve();
      });
    };
    const featureIds = () =>
      Array.from(container.querySelectorAll('[data-testid="features-row"]')).map((el) => el.getAttribute("data-feature"));
    const clickTab = async (id: string) => {
      const btn = container.querySelector<HTMLButtonElement>(`[data-testid="delivery-tab-${id}"]`);
      expect(btn, `delivery-tab-${id}`).not.toBeNull();
      await act(async () => {
        btn!.click();
      });
      await flush();
    };
    const selectMilestone = async (val: string) => {
      const sel = container.querySelector<HTMLSelectElement>('[data-testid="delivery-milestone-filter"]');
      expect(sel, "delivery-milestone-filter").not.toBeNull();
      await act(async () => {
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!;
        setter.call(sel, val);
        sel!.dispatchEvent(new Event("change", { bubbles: true }));
      });
      await flush();
    };

    try {
      await act(async () => {
        root.render(
          createElement(DeliveryTabView, {
            selectedId: null,
            onSelect: vi.fn(),
            window: "7d",
            time: "design",
            media: "dynamic",
          } as never),
        );
      });
      await flush();

      // Features tab lists feature sources only.
      await clickTab("features");
      expect(container.querySelector('[data-testid="delivery-tab-features"]')?.getAttribute("aria-selected")).toBe("true");
      expect(featureIds()).toEqual(["SRC-F1", "SRC-F2"]);

      // Bugs, Technical and Checks each have their own tab in Delivery.
      await clickTab("bugs");
      expect(container.querySelector('[data-testid="delivery-tab-bugs"]')?.getAttribute("aria-selected")).toBe("true");
      expect(featureIds()).toEqual(["SRC-BUG-1", "SRC-BUG-2"]);

      await clickTab("technical");
      expect(container.querySelector('[data-testid="delivery-tab-technical"]')?.getAttribute("aria-selected")).toBe("true");
      expect(featureIds()).toEqual(["SRC-TECH-1"]);

      await clickTab("checks");
      expect(container.querySelector('[data-testid="delivery-tab-checks"]')?.getAttribute("aria-selected")).toBe("true");
      expect(featureIds()).toEqual(["SRC-CHK-1"]);

      // Milestone filter aligns across source-kind tabs and the Delivery board (SRC-1257 / COM-3041).
      await clickTab("features");
      await selectMilestone("M-2.0");
      expect(mockCallToolJson).toHaveBeenCalledWith("delivery_board", { window: "7d", milestone_id: "M-2.0" });
      expect(featureIds()).toEqual(["SRC-F1"]);
      expect(container.querySelector('[data-testid="delivery-milestone-summary"]')?.textContent).toContain(
        "M-2.0 (Release 2.0): 1 of 3 ready",
      );
      expect(container.querySelector('[data-testid="delivery-milestone-blocker"]')?.textContent).toContain(
        "Main blocker: COM-B1 — open question Q-1",
      );

      await clickTab("bugs");
      expect(featureIds()).toEqual(["SRC-BUG-1"]);

      await clickTab("checks");
      expect(featureIds()).toEqual([]);

      await clickTab("board");
      expect(container.querySelector<HTMLSelectElement>('[data-testid="delivery-milestone-filter"]')?.value).toBe("M-2.0");
      expect(container.querySelector('[data-testid="delivery-milestone-summary"]')?.textContent).toContain("1 of 3 ready");
      expect(container.querySelectorAll('[data-testid="delivery-row"]')).toHaveLength(3);
    } finally {
      act(() => root.unmount());
      container.remove();
    }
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

describe("DeliveryFeatures release grouping", () => {
  it("derives release groups from explicit release, tags, and title prefixes", () => {
    expect(deriveReleaseGroup("2.0", [], "Any title")).toBe("Release 2.0");
    expect(deriveReleaseGroup("Release 2.1", ["release-2.0"], "2.0.1: ignored")).toBe("Release 2.1");
    expect(deriveReleaseGroup(null, ["bug", "release-2.0.1"], "Fix something")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["2.0.1"], "Fix something")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["release-2.0"], "Feature")).toBe("Release 2.0");
    expect(deriveReleaseGroup(null, [], "RELEASE 2.0: Polish extensions")).toBe("Release 2.0");
    expect(deriveReleaseGroup(null, [], "Next version (2.0.1): speed up board")).toBe("Release 2.0.1");
    expect(deriveReleaseGroup(null, ["next-version"], "Future work")).toBe("Next version");
    expect(deriveReleaseGroup(null, ["backlog"], "Later idea")).toBe("Backlog");
    expect(deriveReleaseGroup(null, ["bug"], "Unlabelled bug")).toBeNull();
  });

  it("groups features in semver order with rolled-up confirmed/tested/total counts", () => {
    const lanes = [
      {
        lane: "coding",
        rows: [
          row("C1", { source: "SRC-1", title: "2.0.1: Later fix", tags: ["release-2.0.1"], status: "tested" }),
          row("C2", { source: "SRC-2", title: "RELEASE 2.0: Blocker", tags: ["release-2.0"], status: "confirmed" }),
          row("C3", { source: "SRC-2", title: "RELEASE 2.0: Blocker", tags: ["release-2.0"], status: "tested" }),
          row("C4", { source: "SRC-3", title: "General cleanup", tags: ["bug"] }),
          row("C5", { source: "SRC-4", title: "AFTER RELEASE: nice to have", tags: ["next-version"] }),
        ],
      },
    ];
    const features = buildFeatureRows(lanes as never);
    const groups = groupFeaturesByRelease(features);
    expect(groups.map((g) => g.label)).toEqual(["Release 2.0", "Release 2.0.1", "Next version", UNASSIGNED_RELEASE]);
    expect(groups[0]).toMatchObject({ label: "Release 2.0", confirmed: 1, tested: 1, total: 2 });
    expect(groups[1]).toMatchObject({ label: "Release 2.0.1", confirmed: 0, tested: 1, total: 1 });
  });
});

describe("writeOwnerAttrs", () => {
  it("writes owner_rank and owner_paused on sources and skips non-source elements", async () => {
    const callToolJson = vi.fn();
    const mcp = { callToolJson } as never;

    callToolJson.mockResolvedValueOnce({
      aspect: "sources",
      element_type: "source",
      title: "Bug source",
      derived_from: ["MOD-1"],
      attributes: { signature: "sig-1" },
    });
    callToolJson.mockResolvedValueOnce({});
    await writeOwnerAttrs(mcp, "SRC-BUG-1", { owner_rank: 5, owner_paused: false });
    expect(callToolJson).toHaveBeenCalledTimes(2);
    expect(callToolJson).toHaveBeenNthCalledWith(2, "write_element", {
      id: "SRC-BUG-1",
      intent: "update",
      aspect: "sources",
      element_type: "source",
      title: "Bug source",
      derived_from: ["MOD-1"],
      attributes: { signature: "sig-1", owner_rank: 5, owner_paused: false },
    });

    callToolJson.mockClear();
    callToolJson.mockResolvedValueOnce({
      aspect: "non_functional",
      element_type: "requirement",
      title: "NFR",
      derived_from: [],
      attributes: {},
    });
    await writeOwnerAttrs(mcp, "REQ-140", { owner_rank: 1, owner_paused: false });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson).toHaveBeenCalledWith("read_element", { element_id: "REQ-140" });

    callToolJson.mockReset();
    callToolJson.mockRejectedValueOnce(new Error("Element with ID 'MOD-1' not found"));
    await writeOwnerAttrs(mcp, "MOD-1", { owner_rank: 2, owner_paused: false }, { bestEffort: true });
    expect(callToolJson).toHaveBeenCalledTimes(1);

    callToolJson.mockReset();
    callToolJson.mockResolvedValueOnce({
      aspect: "sources",
      element_type: "source",
      title: "Live child",
      derived_from: [],
      attributes: {},
    });
    callToolJson.mockRejectedValueOnce(new Error("live_child_of_deprecated_parent"));
    await writeOwnerAttrs(mcp, "SRC-1320", { owner_rank: 2, owner_paused: false }, { bestEffort: true });
    expect(callToolJson).toHaveBeenCalledTimes(2);

    callToolJson.mockReset();
    callToolJson.mockRejectedValueOnce(new Error("Element with ID 'MOD-1' not found"));
    await expect(
      writeOwnerAttrs(mcp, "MOD-1", { owner_rank: 2, owner_paused: false }),
    ).rejects.toThrow("MOD-1");
  });
});

// @implements WID-165
// @implements WID-165.render_delivery_burndown
describe("DeliveryBurndown", () => {
  it("delivery burndown tab", async () => {
    // E3: Design × Dynamic keeps its three-view limit (Interaction, Agents, Delivery) with no fourth view.
    registerSpecSection();
    registerTimelineSection();
    const designDynamicViews = getAllViews()
      .filter((entry) => entry.view.timeAxis === "design" && entry.view.mediaAxis === "dynamic")
      .map((entry) => entry.view.id);
    expect(designDynamicViews).toHaveLength(3);
    expect(designDynamicViews).toEqual(expect.arrayContaining(["interaction", "timeline", "delivery"]));

    // 14 daily points (E7), ending with measured 21.10 (40/42) and 22.10 (75/86, 58 open).
    const sourceSeries = [
      { date: "2026-10-09", received: 18, closed: 20, confirmed: 20, deprecated: 0, convergence: 2, remaining_scope: 92 },
      { date: "2026-10-10", received: 22, closed: 24, confirmed: 24, deprecated: 0, convergence: 2, remaining_scope: 90 },
      { date: "2026-10-11", received: 15, closed: 18, confirmed: 18, deprecated: 0, convergence: 3, remaining_scope: 87 },
      { date: "2026-10-12", received: 20, closed: 22, confirmed: 22, deprecated: 0, convergence: 2, remaining_scope: 85 },
      { date: "2026-10-13", received: 25, closed: 28, confirmed: 28, deprecated: 0, convergence: 3, remaining_scope: 82 },
      { date: "2026-10-14", received: 19, closed: 21, confirmed: 21, deprecated: 0, convergence: 2, remaining_scope: 80 },
      { date: "2026-10-15", received: 21, closed: 24, confirmed: 24, deprecated: 0, convergence: 3, remaining_scope: 77 },
      { date: "2026-10-16", received: 20, closed: 23, confirmed: 23, deprecated: 0, convergence: 3, remaining_scope: 74 },
      { date: "2026-10-17", received: 17, closed: 20, confirmed: 20, deprecated: 0, convergence: 3, remaining_scope: 71 },
      { date: "2026-10-18", received: 16, closed: 18, confirmed: 18, deprecated: 0, convergence: 2, remaining_scope: 69 },
      { date: "2026-10-19", received: 24, closed: 22, confirmed: 22, deprecated: 0, convergence: -2, remaining_scope: 71 },
      { date: "2026-10-20", received: 30, closed: 30, confirmed: 30, deprecated: 0, convergence: 0, remaining_scope: 71 },
      { date: "2026-10-21", received: 40, closed: 42, confirmed: 42, deprecated: 0, convergence: 2, remaining_scope: 69 },
      { date: "2026-10-22", received: 75, closed: 86, confirmed: 80, deprecated: 6, convergence: 11, remaining_scope: 58 },
    ];
    const elementSeries = sourceSeries.map((p, idx) => ({
      date: p.date,
      received: p.received * 2,
      closed: p.closed * 2 + 2,
      confirmed: p.closed * 2,
      deprecated: 2,
      convergence: p.closed * 2 + 2 - p.received * 2,
      remaining_scope: Math.max(0, 220 - idx * 7),
    }));

    mockCallToolJson.mockReset();
    mockCallToolJson.mockImplementation(async (tool: string) => {
      if (tool === "delivery_board") {
        return {
          available: true,
          window: "14d",
          lanes: [{ lane: "coding", count: 0, rows: [] }],
          convergence_burndown: {
            sources: {
              unit: "sources",
              days: 14,
              as_of: "2026-10-22",
              open_scope: 58,
              today: sourceSeries[sourceSeries.length - 1],
              avg_convergence: 2.71,
              trend: {
                window_days: 7,
                short_window_days: 3,
                avg_3d: 4.33,
                avg_7d: 2.71,
                delta: 1.62,
                direction: "improving",
              },
              projection: {
                avg_convergence: 2.71,
                converging: true,
                days_to_zero: 22,
                projected_zero_date: "2026-11-13",
                points: Array.from({ length: 7 }, (_, i) => ({
                  date: `2026-10-${23 + i}`,
                  remaining_scope: Math.max(0, Number((58 - 2.71 * (i + 1)).toFixed(2))),
                })),
              },
              series: sourceSeries,
            },
            elements: {
              unit: "elements",
              days: 14,
              as_of: "2026-10-22",
              open_scope: 129,
              today: elementSeries[elementSeries.length - 1],
              avg_convergence: 7.43,
              trend: {
                window_days: 7,
                short_window_days: 3,
                avg_3d: 10.67,
                avg_7d: 7.43,
                delta: 3.24,
                direction: "improving",
              },
              projection: {
                avg_convergence: 7.43,
                converging: true,
                days_to_zero: 18,
                projected_zero_date: "2026-11-09",
                points: Array.from({ length: 7 }, (_, i) => ({
                  date: `2026-10-${23 + i}`,
                  remaining_scope: Math.max(0, Number((129 - 7.43 * (i + 1)).toFixed(2))),
                })),
              },
              series: elementSeries,
            },
          },
        };
      }
      return {};
    });

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    const flush = async () => {
      await act(async () => {
        await Promise.resolve();
      });
    };

    try {
      await act(async () => {
        root.render(
          createElement(DeliveryTabView, {
            selectedId: null,
            onSelect: vi.fn(),
            window: "14d",
            time: "design",
            media: "dynamic",
          } as never),
        );
      });
      await flush();

      // Burndown tab appears immediately next to Board inside Delivery.
      const tabButtons = Array.from(container.querySelectorAll<HTMLButtonElement>('[data-testid="delivery-tabs"] [role="tab"]'));
      const tabIds = tabButtons.map((b) => b.getAttribute("data-testid"));
      const boardIndex = tabIds.indexOf("delivery-tab-board");
      const burndownIndex = tabIds.indexOf("delivery-tab-burndown");
      expect(boardIndex).toBeGreaterThanOrEqual(0);
      expect(burndownIndex).toBe(boardIndex + 1);
      expect(tabButtons[burndownIndex].textContent).toBe("Burndown");

      // Open the Burndown tab.
      await act(async () => {
        tabButtons[burndownIndex].click();
      });
      await flush();

      expect(container.querySelector('[data-testid="delivery-tab-burndown"]')?.getAttribute("aria-selected")).toBe("true");
      const burndownRoot = container.querySelector('[data-spec-id="WID-165"][data-testid="delivery-burndown"]');
      expect(burndownRoot).not.toBeNull();
      expect(mockCallToolJson).toHaveBeenCalledWith("delivery_board", { window: "14d" });

      // Classic release burndown chart: 14 days (E7), remaining scope line, under-axis received bars, projection line (E5).
      const svg = burndownRoot!.querySelector('[data-testid="burndown-chart"]')!;
      expect(svg).not.toBeNull();
      expect(svg.getAttribute("data-unit")).toBe("sources");

      const dayPoints = Array.from(svg.querySelectorAll('[data-testid="burndown-day-point"]'));
      expect(dayPoints).toHaveLength(14);
      expect(dayPoints[12].getAttribute("data-date")).toBe("2026-10-21");
      expect(dayPoints[12].getAttribute("data-received")).toBe("40");
      expect(dayPoints[12].getAttribute("data-closed")).toBe("42");
      expect(dayPoints[13].getAttribute("data-date")).toBe("2026-10-22");
      expect(dayPoints[13].getAttribute("data-received")).toBe("75");
      expect(dayPoints[13].getAttribute("data-closed")).toBe("86");
      expect(dayPoints[13].getAttribute("data-open-scope")).toBe("58");

      const remainingLine = svg.querySelector('[data-testid="burndown-remaining-line"]');
      expect(remainingLine).not.toBeNull();
      expect(remainingLine!.getAttribute("points")!.split(" ")).toHaveLength(14);

      const zeroY = Number(svg.getAttribute("data-zero-y"));
      const receivedBars = Array.from(svg.querySelectorAll('[data-testid="burndown-received-bar"]'));
      expect(receivedBars).toHaveLength(14);
      for (const bar of receivedBars) {
        // Under-axis bars start at the zero axis and extend downward.
        expect(Number(bar.getAttribute("y"))).toBeGreaterThanOrEqual(zeroY);
        expect(Number(bar.getAttribute("height"))).toBeGreaterThan(0);
      }

      const projectionLine = svg.querySelector('[data-testid="burndown-projection-line"]');
      expect(projectionLine).not.toBeNull();
      expect(projectionLine!.getAttribute("points")!.split(" ").length).toBeGreaterThanOrEqual(2);

      // Convergence KPI summary with 3-7-day trend (E4).
      const kpi = burndownRoot!.querySelector('[data-testid="convergence-kpi"]')!;
      expect(kpi.querySelector('[data-testid="kpi-convergence"]')?.textContent).toContain("+11 sources/day");
      expect(kpi.querySelector('[data-testid="kpi-convergence"]')?.textContent).toContain("Closed 86 − Received 75");
      expect(kpi.querySelector('[data-testid="kpi-open-scope"]')?.textContent).toContain("58 sources");
      expect(kpi.querySelector('[data-testid="kpi-convergence-trend"]')?.textContent).toContain("+2.7 sources/day");
      expect(kpi.querySelector('[data-testid="kpi-convergence-trend"]')?.textContent).toContain("Converging");
      expect(kpi.querySelector('[data-testid="kpi-projection"]')?.textContent).toContain("22 days");

      // Unit switch between sources and elements (E4).
      const sourcesBtn = burndownRoot!.querySelector<HTMLButtonElement>('[data-testid="burndown-unit-sources"]')!;
      const elementsBtn = burndownRoot!.querySelector<HTMLButtonElement>('[data-testid="burndown-unit-elements"]')!;
      expect(sourcesBtn.getAttribute("aria-pressed")).toBe("true");
      expect(elementsBtn.getAttribute("aria-pressed")).toBe("false");

      await act(async () => {
        elementsBtn.click();
      });
      await flush();

      expect(elementsBtn.getAttribute("aria-pressed")).toBe("true");
      expect(sourcesBtn.getAttribute("aria-pressed")).toBe("false");
      expect(burndownRoot!.querySelector('[data-testid="burndown-chart"]')?.getAttribute("data-unit")).toBe("elements");
      expect(kpi.querySelector('[data-testid="kpi-convergence"]')?.textContent).toContain("+24 elements/day");
      expect(kpi.querySelector('[data-testid="kpi-open-scope"]')?.textContent).toContain("129 elements");
      expect(kpi.querySelector('[data-testid="kpi-convergence-trend"]')?.textContent).toContain("+7.4 elements/day");
      expect(kpi.querySelector('[data-testid="kpi-projection"]')?.textContent).toContain("18 days");
    } finally {
      act(() => root.unmount());
      container.remove();
    }
  });
});
