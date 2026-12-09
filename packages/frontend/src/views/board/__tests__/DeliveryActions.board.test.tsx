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
});
