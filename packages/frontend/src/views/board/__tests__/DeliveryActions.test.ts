/** @implements CON-050 */
import { describe, it, expect, vi } from "vitest";
import { confirmText, actionCall, sendAction, type DeliveryAction } from "../deliveryActions";

const CASES: [DeliveryAction, string][] = [
  [{ kind: "reanalyze", sourceId: "SRC-1" }, "SRC-1"],
  [{ kind: "replan", elementId: "REQ-7" }, "REQ-7"],
  [{ kind: "engine" }, "engine"],
];

describe("delivery actions", () => {
  it.each(CASES)("confirm names action and target %#", (a, target) => {
    expect(confirmText(a)).toContain(target);
  });
  it("confirm sends the existing MCP call", async () => {
    const mcp = { callToolJson: vi.fn().mockResolvedValue({ task_id: "T-1" }) };
    const r = await sendAction(mcp as never, { kind: "replan", elementId: "REQ-7" });
    expect(mcp.callToolJson).toHaveBeenCalledWith("spec_editor_system", actionCall({ kind: "replan", elementId: "REQ-7" }).args);
    expect(r.text).toContain("T-1");
  });
});
