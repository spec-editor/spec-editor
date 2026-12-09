// @vitest-environment jsdom
/** @implements COM-308
 * @implements COM-1190 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/mcp/McpClient", () => ({ getMcpBaseUrl: () => "http://x", getProjectPath: () => "/p" }));
import { CopyLabel } from "../CopyLabel";
import { RunTextLog } from "@/views/element/RunTextLog";

const { mcp } = vi.hoisted(() => ({ mcp: { callToolJson: async () => ({ events: [] }) } }));
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

async function render(core: object): Promise<HTMLElement> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ core }) })) as never;
  const host = document.createElement("div");
  document.body.appendChild(host);
  await act(async () => {
    createRoot(host).render(<CopyLabel />);
  });
  return host;
}

describe("green stand copy label", () => {
  it("shows the revision on the green copy", async () => {
    const host = await render({ copy: "green", revision: "abc123" });
    expect(host.textContent).toBe("green stand · revision abc123");
  });
  it("shows nothing on the blue copy", async () => {
    const host = await render({ copy: "blue", revision: "abc123" });
    expect(host.textContent).toBe("");
  });

  it("run log header shows copy label as its first line on the green copy", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ core: { copy: "green", revision: "r9" } }) })) as never;
    const host = document.createElement("div");
    document.body.appendChild(host);
    await act(async () => {
      createRoot(host).render(<RunTextLog />);
    });
    const log = host.querySelector('[data-testid="run-text-log"]');
    const first = log?.firstElementChild;
    expect(first?.getAttribute("data-testid")).toBe("copy-label");
    expect(first?.textContent).toBe("green stand · revision r9");
  });

  it("app bar has no copy label", () => {
    const dir = join(__dirname, "..");
    for (const f of readdirSync(dir).filter((n) => /\.tsx?$/.test(n) && n !== "CopyLabel.tsx")) {
      expect(readFileSync(join(dir, f), "utf8")).not.toMatch(/CopyLabel|copy-label/);
    }
    const page = readFileSync(join(dir, "../../pages/index.tsx"), "utf8");
    expect(page).not.toMatch(/CopyLabel|copy-label/);
  });
});
