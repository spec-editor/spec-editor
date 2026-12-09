// @vitest-environment jsdom
/**
 * @implements CON-094
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ElementDetail } from "../ElementDetail";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useControlVisibility", () => ({ useControlVisibility: () => true }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const CARD = {
  available: true,
  title: "Thing",
  status: "draft",
  aspect: "modules",
  element_type: "component",
  parent: "MOD-1",
  titles: { "MOD-1": "Parent module", "SRC-1": "Owner review" },
  tags: ["ui", "card"],
  derived_from: ["SRC-1"],
  last_change: { ts: new Date(Date.now() - 5 * 60_000).toISOString(), agent: "ann" },
  content: "",
  own: { plan: { plan_id: "PLAN-1", status: "in_progress" }, tasks: [{ task_id: "PLAN-1::T1", status: "running" }], verify: [], deploy: null },
};
const IDENTITY = { project_key: "test", project_path: "/test/project" };

let container: HTMLDivElement;
let root: Root;
let card: Record<string, unknown>;
const onOpenLineage = vi.fn();
const onChanged = vi.fn();

const q = (testid: string) => container.querySelector(`[data-testid="${testid}"]`);

async function mount(elementId = "COM-1") {
  await act(async () => {
    root = createRoot(container);
    root.render(<ElementDetail elementId={elementId} onOpenLineage={onOpenLineage} onChanged={onChanged} />);
  });
}

beforeEach(() => {
  card = CARD;
  onChanged.mockReset();
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) =>
    tool === "load_card" ? card : tool === "get_project_info" ? IDENTITY : tool === "code_bindings" ? { bindings: [] } : { aspects: [] },
  );
  container = document.createElement("div");
  document.body.appendChild(container);
});

// @implements COM-1849
describe("human-confirmed source deletion", () => {
  async function openDelete() {
    await mount("SRC-1");
    await act(async () => (q("element-card-overflow-btn") as HTMLElement).click());
    await act(async () => (q("edit-detail-delete-btn") as HTMLElement).click());
    expect(container.querySelector('[role="alertdialog"]')?.textContent).toContain("Delete SRC-1?");
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(0);
  }

  it("does not delete when the confirmation is cancelled", async () => {
    await openDelete();
    await act(async () => (q("edit-confirm-cancel") as HTMLElement).click());
    expect(container.querySelector('[role="alertdialog"]')).toBeNull();
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(0);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("does not delete when the confirmation is dismissed with Escape", async () => {
    await openDelete();
    await act(async () => window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
    expect(container.querySelector('[role="alertdialog"]')).toBeNull();
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(0);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("sends force=true after one confirmation and reports tree removal", async () => {
    await openDelete();
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "get_project_info" ? IDENTITY : { status: "ok", element_id: "SRC-1" },
    );
    await act(async () => (q("edit-confirm-confirm") as HTMLElement).click());
    expect(callToolJson).toHaveBeenCalledWith("delete_element", { element_id: "SRC-1", force: true, ...IDENTITY });
    expect(onChanged).toHaveBeenCalledWith("SRC-1", "deleted");
    expect(container.textContent).toContain("Element SRC-1 deleted.");
  });

  it("shows a server refusal without removing the element or retrying", async () => {
    await openDelete();
    callToolJson.mockImplementation(async (tool: string) =>
      tool === "get_project_info" ? IDENTITY : { status: "error", message: "Access denied" },
    );
    await act(async () => (q("edit-confirm-confirm") as HTMLElement).click());
    expect(onChanged).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Access denied");
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(1);
    expect(container.querySelector('[role="alertdialog"]')).toBeNull();
  });

  it.each([
    { project_key: "", project_path: "/test/project" },
    { project_key: "test", project_path: "" },
  ])("keeps the source when the server identity is incomplete: %j", async (identity) => {
    await openDelete();
    callToolJson.mockResolvedValueOnce(identity);
    await act(async () => (q("edit-confirm-confirm") as HTMLElement).click());
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(0);
    expect(onChanged).not.toHaveBeenCalled();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("did not identify the project");
  });

  it("keeps the source when project discovery fails", async () => {
    await openDelete();
    callToolJson.mockRejectedValueOnce(new Error("Server unavailable"));
    await act(async () => (q("edit-confirm-confirm") as HTMLElement).click());
    expect(callToolJson.mock.calls.filter(([tool]) => tool === "delete_element")).toHaveLength(0);
    expect(onChanged).not.toHaveBeenCalled();
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("Server unavailable");
  });
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("element card header chips and menu", () => {
  it("STE-060 shows one short message for a missing element without section errors or Retry", async () => {
    card = { error: "Element 'COM-1' not found", error_code: "element_not_found" };
    await mount();
    // STE-060 is a step, not a screen/widget/control, so REQ-006 gives it no
    // data-spec-id marker; the card's not-found state is what shows it.
    expect(container.querySelectorAll('[data-view-card-state="not-found"]')).toHaveLength(1);
    expect(container.textContent).toBe("Element COM-1 not found.");
    expect(container.querySelectorAll(".error-state, .element-card-section, button")).toHaveLength(0);
  });

  it("element card header: status chip with icon and label, then type, delivery state, tags and sources", async () => {
    await mount();
    const status = q("design-header-status")!;
    expect(status.querySelector("svg[data-icon='draft']")).not.toBeNull();
    expect(status.textContent).toBe("draft");
    const chips = [...q("design-header-chips")!.children].map((c) => `${c.getAttribute("data-chip")}:${c.textContent}`);
    expect(chips).toEqual(["status:draft", "type:component", "delivery:coding", "tag:ui", "tag:card", "derived-from:SRC-1"]);
  });

  it("element card header: breadcrumb, copyable id badge and the Updated line", async () => {
    const writeText = vi.fn();
    Object.assign(navigator, { clipboard: { writeText } });
    await mount();
    expect(q("design-header-breadcrumb")!.textContent).toBe("modules › Parent module");
    (q("design-header-id") as HTMLElement).click();
    expect(writeText).toHaveBeenCalledWith("COM-1");
    const line = q("design-header-last-change")!;
    expect(line.textContent).toMatch(/^Updated \d{2}\.\d{2} \d{2}:\d{2} by ann$/);
    expect(line.querySelector("time")!.getAttribute("datetime")).toBe(CARD.last_change.ts);
  });

  it("element card header: the breadcrumb of an element without a parent is the aspect alone", async () => {
    card = { ...CARD, parent: null };
    await mount();
    expect(q("design-header-breadcrumb")!.textContent).toBe("modules");
    expect(q("design-header-parent")).toBeNull();
  });

  it("element card header: Edit, New sibling, Lineage and Delete are only in the overflow menu", async () => {
    await mount();
    expect(q("edit-detail-delete-btn")).toBeNull();
    expect(q("edit-detail-edit-btn")).toBeNull();
    await act(async () => (q("element-card-overflow-btn") as HTMLElement).click());
    const items = [...q("element-card-overflow-menu")!.children].map((b) => b.textContent);
    expect(items).toEqual(["Edit", "New sibling", "Lineage", "Delete"]);
    expect(container.querySelectorAll('[data-testid="edit-detail-delete-btn"]')).toHaveLength(1);
    await act(async () => (q("edit-detail-lineage-btn") as HTMLElement).click());
    expect(onOpenLineage).toHaveBeenCalledWith("COM-1");
    expect(q("element-card-overflow-menu")).toBeNull();
  });

  it("element card header: the E key opens Edit", async () => {
    await mount();
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "e" }));
    });
    expect(callToolJson).toHaveBeenCalledWith("read_element", { element_id: "COM-1" });
    expect(q("design-header")).toBeNull();
  });
});
