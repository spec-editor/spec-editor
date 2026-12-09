// @vitest-environment jsdom
/**
 * @implements CON-051 — the Delivery row's Mark obsolete / Restore action
 * writes through breakpoint_set_lifecycle after confirmation and offers Undo.
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

const callToolJson = vi.fn(async (tool: string) => (tool === "breakpoint_get" ? { lifecycle_state: "active" } : {}));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => ({ callToolJson }) }));

import { BreakpointRowActions } from "../BreakpointRowActions";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("BreakpointRowActions", () => {
  it("offers Mark obsolete, asks for confirmation, then shows Undo", async () => {
    const el = document.createElement("div");
    document.body.appendChild(el);
    await act(async () => {
      createRoot(el).render(<BreakpointRowActions breakpointId="SRC-BP-1" />);
    });
    const toggle = el.querySelector<HTMLButtonElement>('[data-testid="delivery-bp-lifecycle-toggle"]')!;
    expect(toggle.textContent).toMatch(/obsolete/i);
    await act(async () => toggle.click());
    expect(callToolJson).not.toHaveBeenCalledWith("breakpoint_set_lifecycle", expect.anything());
    const confirm = [...document.querySelectorAll("button")].find((b) => /obsolete|confirm/i.test(b.textContent ?? "") && b !== toggle)!;
    await act(async () => confirm.click());
    expect(callToolJson).toHaveBeenCalledWith("breakpoint_set_lifecycle", expect.objectContaining({ id: "SRC-BP-1", lifecycle: "obsolete" }));
    expect(el.querySelector('[data-testid="delivery-bp-lifecycle-undo"]')).not.toBeNull();
  });
});
