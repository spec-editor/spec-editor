// @vitest-environment jsdom
/** @implements COM-1736 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/mcp/McpClient", () => ({ getMcpBaseUrl: () => "http://x" }));
import { StandBanner } from "../StandBanner";
import { ArchiveSourcesNotice } from "../ArchiveSourcesNotice";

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

async function renderNotice(response: () => Promise<{ ok: boolean; json: () => Promise<object> }>): Promise<{ host: HTMLElement; fetchMock: ReturnType<typeof vi.fn> }> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const fetchMock = vi.fn(response);
  globalThis.fetch = fetchMock as never;
  const host = document.createElement("div");
  document.body.appendChild(host);
  await act(async () => {
    createRoot(host).render(<ArchiveSourcesNotice />);
  });
  return { host, fetchMock };
}

describe("archive sources notice", () => {
  it("archive sources notice hides when count is 0 or unavailable", async () => {
    const zero = await renderNotice(async () => ({ ok: true, json: async () => ({ count: 0, days: 7 }) }));
    expect(zero.host.textContent).toBe("");

    const failed = await renderNotice(async () => ({ ok: false, json: async () => ({}) }));
    expect(failed.host.textContent).toBe("");
  });

  it("archive sources notice shows count, CLI guidance, and is dismissible", async () => {
    const { host, fetchMock } = await renderNotice(async () => ({
      ok: true,
      json: async () => ({ count: 3, days: 7 }),
    }));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("http://x/api/model/archivable-sources");
    expect(host.textContent).toContain("3 deprecated sources older than 7 days");
    expect(host.textContent).toContain("spec-editor source archive");
    expect(host.querySelector('[data-component-id="COM-3229"]')).not.toBeNull();

    const dismiss = host.querySelector('button[aria-label="Dismiss archive sources notice"]') as HTMLButtonElement | null;
    expect(dismiss).not.toBeNull();
    await act(async () => {
      dismiss?.click();
    });
    expect(host.textContent).toBe("");
    // Strictly read-only: dismissing does not trigger any follow-up request.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
