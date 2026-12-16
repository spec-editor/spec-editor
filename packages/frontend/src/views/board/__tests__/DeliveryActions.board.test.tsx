// @vitest-environment jsdom
/**
 * @implements CON-050 — the three confirmations on the Delivery board: they name action and
 * target, cancel sends no MCP call, confirm sends the existing call, the result shows in the
 * starting row / board.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const callToolJson = vi.fn();
const client = { callToolJson };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => client }));

import { DeliveryBoard } from "../DeliveryBoard";
import { actionCall, confirmText, sendAction } from "../deliveryActions";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BOARD = {
  available: true,
  window: "7d",
  milestones: [
    { id: "M-2.0", title: "Release 2.0", kind: "release", target: "2026-12-31" },
    { id: "M-DONE", title: "Done", kind: "release", target: "2026-10-01" },
  ],
  lanes: [
    {
      lane: "analysis",
      count: 1,
      rows: [{ element: "SRC-1", source: "SRC-1", plan: null, where_now: { state: "analysis" }, last_plan_event: "task/started", next_step: null, question_id: null }],
    },
    {
      lane: "manager",
      count: 1,
      rows: [{ element: "SRC-BP-1", source: "SRC-BP-1", plan: null, where_now: { state: "waiting" }, last_plan_event: "task/started", next_step: null, question_id: null }],
    },
    {
      lane: "coding",
      count: 1,
      rows: [{ element: "MOD-1", source: "SRC-1", plan: "PLAN-MOD-1", where_now: { state: "running" }, last_plan_event: "task/started", next_step: null, question_id: null }],
    },
  ],
};

let container: HTMLDivElement;
let root: Root;
const onOpenElement = vi.fn();

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

function click(testid: string) {
  const el = container.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
  expect(el, testid).not.toBeNull();
  act(() => el!.click());
}

const text = (testid: string) => container.querySelector(`[data-testid="${testid}"]`)?.textContent ?? "";
const actionCalls = () => callToolJson.mock.calls.filter((c) => c[0] === "spec_editor_system");

beforeEach(async () => {
  callToolJson.mockReset();
  onOpenElement.mockReset();
  callToolJson.mockImplementation(async (tool: string, args: { command?: string }) => {
    if (tool === "delivery_board") return BOARD;
    if (tool === "breakpoint_get") return { lifecycle_state: "active" };
    if (args.command === "engine_step") return { fired: [1, 2] };
    return { task_id: "T-9" };
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<DeliveryBoard window="7d" onOpenElement={onOpenElement} />));
  await flush();
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("Delivery tab manual actions", () => {
  it("delivery-action-engine confirmation names action; cancel sends nothing", () => {
    click("delivery-action-engine");
    expect(text("delivery-confirm")).toContain("Run the engine now");
    click("delivery-confirm-cancel");
    expect(container.querySelector('[data-testid="delivery-confirm"]')).toBeNull();
    expect(actionCalls()).toHaveLength(0);
  });

  it("reanalyze and replan actions name target and send the existing MCP calls", async () => {
    expect(confirmText({ kind: "reanalyze", sourceId: "SRC-1" })).toContain("Re-analyze source SRC-1");
    expect(confirmText({ kind: "replan", elementId: "SRC-1" })).toContain("Re-plan element SRC-1");

    const reanalyze = await sendAction(client, { kind: "reanalyze", sourceId: "SRC-1" });
    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", actionCall({ kind: "reanalyze", sourceId: "SRC-1" }).args);
    expect(reanalyze.text).toContain("T-9");

    const replan = await sendAction(client, { kind: "replan", elementId: "SRC-1" });
    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", actionCall({ kind: "replan", elementId: "SRC-1" }).args);
    expect(replan.ok).toBe(true);
  });

  it("confirm run engine sends engine_step; result appears on the board", async () => {
    click("delivery-action-engine");
    click("delivery-confirm-ok");
    await flush();
    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", { command: "engine_step" });
    expect(text("delivery-result-board")).toContain("2 fired");
  });

  /** @implements WID-084 @implements CON-050 @implements CON-051 */
  it("row action controls open confirmation without opening the element; clicking outside controls opens it", () => {
    const rows = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')];
    const bpRow = rows.find((r) => r.textContent?.includes("SRC-BP-1"))!;
    const modRow = rows.find((r) => r.textContent?.includes("MOD-1"))!;
    expect(bpRow).toBeTruthy();
    expect(modRow).toBeTruthy();

    act(() => bpRow.querySelector<HTMLElement>("details.card-menu > summary")!.click());
    act(() => bpRow.querySelector<HTMLElement>('[data-testid="delivery-bp-lifecycle-toggle"]')!.click());
    expect(container.querySelector('[data-testid="bp-obsolete-toggle-dialog"]')).not.toBeNull();
    expect(onOpenElement).not.toHaveBeenCalled();
    act(() => container.querySelector<HTMLElement>('[data-testid="bp-obsolete-toggle-cancel"]')!.click());
    expect(container.querySelector('[data-testid="bp-obsolete-toggle-dialog"]')).toBeNull();
    expect(onOpenElement).not.toHaveBeenCalled();

    act(() => modRow.querySelector<HTMLElement>("details.card-menu > summary")!.click());
    act(() => modRow.querySelector<HTMLElement>('[data-testid="delivery-action-replan"]')!.click());
    expect(text("delivery-confirm")).toContain("MOD-1");
    expect(onOpenElement).not.toHaveBeenCalled();
    click("delivery-confirm-cancel");
    expect(container.querySelector('[data-testid="delivery-confirm"]')).toBeNull();
    expect(onOpenElement).not.toHaveBeenCalled();

    act(() => modRow.querySelector<HTMLElement>('[data-testid="delivery-last-event"]')!.click());
    expect(onOpenElement).toHaveBeenCalledWith("MOD-1");
  });

  /** @implements WID-084 */
  it("shows each id once per row: source row omits duplicate source, derived row shows source once", () => {
    const rows = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')];
    const srcRow = rows.find((r) => r.querySelector("strong")?.textContent === "SRC-1")!;
    const modRow = rows.find((r) => r.querySelector("strong")?.textContent === "MOD-1")!;
    expect(srcRow.textContent!.split("SRC-1").length - 1).toBe(1);
    expect(modRow.textContent!.split("MOD-1").length - 1).toBe(1);
    expect(modRow.textContent!.split("SRC-1").length - 1).toBe(1);
  });

  /** @implements COM-3041 */
  it("milestone filter narrows cards and shows progress and main blocker", async () => {
    const setSelect = (val: string) => {
      const select = container.querySelector<HTMLSelectElement>('[data-testid="delivery-milestone-filter"]')!;
      expect(select).not.toBeNull();
      act(() => {
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!;
        setter.call(select, val);
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
    };

    // Initially no milestone selected: summary is hidden and all 3 cards appear.
    expect(container.querySelector('[data-testid="delivery-milestone-summary"]')).toBeNull();
    expect(container.querySelectorAll('[data-testid="delivery-row"]')).toHaveLength(3);

    const m20Board = {
      available: true,
      window: "7d",
      milestones: BOARD.milestones,
      milestone: {
        id: "M-2.0",
        title: "Release 2.0",
        ready: 1,
        total: 3,
        progress: "1 of 3 ready",
        summary: "1 of 3 ready",
        main_blocker: {
          element: "REQ-5",
          title: "Blocker req",
          reason: "open question Q-9",
        },
      },
      lanes: [
        {
          lane: "coding",
          count: 1,
          rows: [
            {
              element: "MOD-1",
              source: "SRC-1",
              plan: "PLAN-MOD-1",
              where_now: { state: "running" },
              last_plan_event: "task/started",
              next_step: null,
              question_id: null,
            },
          ],
        },
      ],
    };

    const mDoneBoard = {
      available: false,
      reason: "no element in flight for milestone M-DONE in window 7d",
      window: "7d",
      milestones: BOARD.milestones,
      milestone: {
        id: "M-DONE",
        title: "Done",
        ready: 1,
        total: 1,
        progress: "1 of 1 ready",
        summary: "1 of 1 ready",
        main_blocker: null,
      },
      lanes: [],
    };

    callToolJson.mockImplementation(async (tool: string, args: { milestone_id?: string }) => {
      if (tool === "delivery_board") {
        if (args.milestone_id === "M-2.0") return m20Board;
        if (args.milestone_id === "M-DONE") return mDoneBoard;
        return BOARD;
      }
      return {};
    });

    // Select M-2.0: calls delivery_board with milestone_id, narrows cards, shows progress & blocker.
    setSelect("M-2.0");
    await flush();
    expect(callToolJson).toHaveBeenCalledWith("delivery_board", { window: "7d", milestone_id: "M-2.0" });
    expect(container.querySelectorAll('[data-testid="delivery-row"]')).toHaveLength(1);
    expect(text("delivery-milestone-summary")).toContain("M-2.0 (Release 2.0): 1 of 3 ready");
    expect(text("delivery-milestone-summary")).toContain("Main blocker: REQ-5 — open question Q-9");
    expect(text("delivery-milestone-progress")).toContain("1 of 3 ready");
    expect(text("delivery-milestone-blocker")).toContain("REQ-5 — open question Q-9");

    // Select M-DONE: shows progress and "Main blocker: none".
    setSelect("M-DONE");
    await flush();
    expect(callToolJson).toHaveBeenCalledWith("delivery_board", { window: "7d", milestone_id: "M-DONE" });
    expect(container.querySelectorAll('[data-testid="delivery-row"]')).toHaveLength(0);
    expect(text("delivery-milestone-progress")).toContain("1 of 1 ready");
    expect(text("delivery-milestone-blocker")).toContain("Main blocker: none");

    // Clear filter: restores full board and hides summary line.
    setSelect("");
    await flush();
    const boardCalls = callToolJson.mock.calls.filter((c) => c[0] === "delivery_board");
    expect(boardCalls[boardCalls.length - 1]).toEqual(["delivery_board", { window: "7d" }]);
    expect(container.querySelector('[data-testid="delivery-milestone-summary"]')).toBeNull();
    expect(container.querySelectorAll('[data-testid="delivery-row"]')).toHaveLength(3);
  });
});
