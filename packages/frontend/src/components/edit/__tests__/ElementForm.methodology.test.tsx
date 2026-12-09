// @vitest-environment jsdom
/** @implements CON-021 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { createRoot } from "react-dom/client";
import { act } from "react";
import { ElementForm } from "../ElementForm";
import { resetMethodology } from "@/mcp/methodologyStore";
import { invalidateElementList } from "@/mcp/elementList";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const callToolJson = vi.fn();
const mcp = { callToolJson };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

const METHOD = { aspects: [{ name: "spec", title: "Spec", element_types: [{ name: "requirement", title: "Req" }] }] };
let methodFails = false;

beforeEach(() => {
  resetMethodology();
  invalidateElementList();
  methodFails = false;
  callToolJson.mockReset();
  callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "get_methodology") {
      if (methodFails) throw new Error("boom");
      return METHOD;
    }
    return { elements: [] };
  });
});

async function open() {
  const el = document.createElement("div");
  document.body.appendChild(el);
  const root = createRoot(el);
  await act(async () => {
    root.render(<ElementForm mode="create" onSaved={() => {}} onCancel={() => {}} />);
  });
  return { el, root };
}

const calls = () => callToolJson.mock.calls.filter((c) => c[0] === "get_methodology").length;

describe("ElementForm methodology store", () => {
  it("waits for methodology before saving an edit, then preserves attributes and sends update intent", async () => {
    let resolveMethod!: (value: typeof METHOD) => void;
    callToolJson.mockImplementation((tool: string) => {
      if (tool === "get_methodology") return new Promise((resolve) => { resolveMethod = resolve; });
      if (tool === "write_element") return Promise.resolve({ status: "ok", element_id: "SRC-195" });
      return Promise.resolve({ elements: [] });
    });
    const el = document.createElement("div");
    document.body.appendChild(el);
    const root = createRoot(el);
    const onSaved = vi.fn();
    await act(async () => {
      root.render(<ElementForm mode="edit" initialValues={{
        aspect: "sources", element_type: "source", id: "SRC-195", title: "Profiling", content: "",
        status: "draft", attributes: { owner_approved: false, preserved: { note: "keep" } },
      }} onSaved={onSaved} onCancel={() => {}} />);
    });
    const submit = el.querySelector('[data-testid="edit-form-submit"]') as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    await act(async () => {
      el.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    expect(callToolJson.mock.calls.some(([tool]) => tool === "write_element")).toBe(false);
    await act(async () => { resolveMethod(METHOD); });
    const label = [...el.querySelectorAll("label")].find((l) => l.textContent === "owner_approved")!;
    const input = label.control as HTMLInputElement;
    expect(input.checked).toBe(false);
    await act(async () => { label.click(); });
    expect(input.checked).toBe(true);
    await act(async () => { submit.click(); });
    expect(callToolJson).toHaveBeenCalledWith("write_element", expect.objectContaining({
      intent: "update", id: "SRC-195", attributes: { owner_approved: true, preserved: { note: "keep" } },
    }));
    expect(onSaved).toHaveBeenCalledWith("SRC-195", "updated");
    await act(async () => { root.unmount(); });
    el.remove();
  });

  it("methodology: opening the form twice makes exactly one request", async () => {
    const a = await open();
    await act(async () => a.root.unmount());
    const b = await open();
    expect(b.el.querySelector('[data-testid="edit-form"]')).toBeTruthy();
    expect(calls()).toBe(1);
  });

  it("methodology: failure shows retry, common fields stay, retry re-requests", async () => {
    methodFails = true;
    const { el } = await open();
    expect(el.querySelector('[data-testid="edit-form-title"]')).toBeTruthy();
    const retry = el.querySelector('[data-testid="edit-form-methodology-retry"]') as HTMLElement;
    expect(retry).toBeTruthy();
    methodFails = false;
    await act(async () => retry.click());
    expect(calls()).toBe(2);
    expect(el.querySelector('[data-testid="edit-form-methodology-retry"]')).toBeNull();
  });
});
