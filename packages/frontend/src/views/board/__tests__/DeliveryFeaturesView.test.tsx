// @vitest-environment jsdom
/**
 * DOM tests for DeliveryFeatures: single stacked progress bar (CON-171) and
 * collapsible on-screen Release grouping.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliveryFeatures } from "../DeliveryFeatures";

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
});
