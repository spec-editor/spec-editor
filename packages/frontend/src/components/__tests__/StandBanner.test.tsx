// @vitest-environment jsdom
/** @implements COM-1736 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/mcp/McpClient", () => ({ getMcpBaseUrl: () => "http://x" }));
import { StandBanner } from "../StandBanner";

async function render(core: object): Promise<HTMLElement> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ core }) })) as never;
  const host = document.createElement("div");
  document.body.appendChild(host);
  await act(async () => {
    createRoot(host).render(<StandBanner />);
  });
  return host;
}

describe("stand banner", () => {
  it("stand banner names the non-blue copy", async () => {
    const host = await render({ copy: "green" });
    expect(host.textContent).toBe("stand copy: green, data not live");
  });
  it("stand banner is absent on the blue copy", async () => {
    expect((await render({ copy: "blue" })).textContent).toBe("");
  });
});
