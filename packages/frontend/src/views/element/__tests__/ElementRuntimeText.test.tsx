// @vitest-environment jsdom
/** @implements WID-101 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ElementRuntimeText } from "../ElementRuntimeText";

const { client } = vi.hoisted(() => ({ client: { callToolJson: vi.fn() } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => client }));

it.each(["pending", "failed", "unavailable"])("keeps the log mounted while the summary is %s", async state => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  window.history.replaceState(null, "", "/?at=2026-10-26T00%3A00%3A00Z");
  client.callToolJson.mockImplementation(async (tool: string) => {
    if (tool === "load_card") {
      if (state === "pending") return new Promise(() => {});
      if (state === "failed") throw new Error("Summary unavailable");
      return { available: false, reason: "No summary" };
    }
    if (tool === "get_trace") return { level: "info", origin: "own" };
    if (tool === "query_runtime") return { events: [{ seq: 1, ts: "2026-10-26T01:00:00Z", level: "info", element_id: "MOD-1", operation: "probe", message: "Event remains visible" }] };
    return {};
  });
  const container = document.createElement("div"), root = createRoot(container);
  document.body.append(container);
  try {
    await act(async () => root.render(<ElementRuntimeText elementId="MOD-1" window="24h" />));
    expect(container.querySelector('[data-testid="run-text-log"]')?.getAttribute("data-spec-id")).toBe("WID-101");
    expect(container.querySelector('[data-testid="run-text-log-line"]')?.textContent).toContain("Event remains visible");
    expect(client.callToolJson).toHaveBeenCalledWith("query_runtime", expect.objectContaining({ element: "MOD-1", since: "2026-10-26T00:00:00Z" }));
  } finally { act(() => root.unmount()); container.remove(); vi.unstubAllGlobals(); vi.clearAllMocks(); }
});
