// @vitest-environment jsdom
// @implements COM-3232
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublishAction, trigger_web_publish } from "@/components/AppBar/PublishAction";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function flush() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("publish_action (COM-3232)", () => {
  it("trigger_web_publish posts payload to /api/publish and returns the live url", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ ok: true, url: "https://live.example/snap/xyz789" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await trigger_web_publish({ endpoint: "https://pub.example/upload" });

    expect(fetchMock).toHaveBeenCalledWith("/api/publish", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: "https://pub.example/upload" }),
    });
    expect(result).toEqual({ ok: true, url: "https://live.example/snap/xyz789" });
  });

  it("trigger_web_publish reports errors and missing live url", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: false, error: "upload_failed" }), {
          status: 500,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    expect(await trigger_web_publish()).toEqual({ ok: false, error: "upload_failed" });

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    expect(await trigger_web_publish()).toEqual({ ok: false, error: "missing_live_url" });
  });

  it("PublishAction opens a popup modal with the link and Copy button without expanding the AppBar", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ ok: true, url: "https://live.example/snap/abc123" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("fetch", fetchMock);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    await act(async () => {
      root = createRoot(container);
      root.render(<PublishAction />);
    });

    const btn = container.querySelector('[data-testid="publish-action-button"]') as HTMLButtonElement | null;
    expect(btn).not.toBeNull();
    expect(btn?.textContent).toBe("Share");

    await act(async () => {
      btn!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    expect(fetchMock).toHaveBeenCalledWith("/api/publish", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    // Link is rendered in a portal modal, NOT inline inside the AppBar span.
    expect(container.querySelector('[data-testid="publish-action-link"]')).toBeNull();
    const link = document.body.querySelector('[data-testid="publish-action-link"]') as HTMLAnchorElement | null;
    expect(link?.getAttribute("href")).toBe("https://live.example/snap/abc123");
    expect(link?.textContent).toBe("https://live.example/snap/abc123");
    expect(document.body.querySelector('[data-testid="publish-action-error"]')).toBeNull();

    const copyBtn = document.body.querySelector('[data-testid="publish-copy-button"]') as HTMLButtonElement | null;
    expect(copyBtn?.textContent).toBe("Copy link");
    await act(async () => {
      copyBtn!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();
    expect(writeText).toHaveBeenCalledWith("https://live.example/snap/abc123");
    expect(copyBtn?.textContent).toBe("Copied!");

    const closeBtn = document.body.querySelector('[data-testid="publish-modal-close"]') as HTMLButtonElement | null;
    await act(async () => {
      closeBtn!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(document.body.querySelector('[data-testid="publish-action-link"]')).toBeNull();
  });

  it("PublishAction displays an error inside the popup modal when publish fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ ok: false, error: "endpoint_unreachable" }), {
          status: 502,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    await act(async () => {
      root = createRoot(container);
      root.render(<PublishAction />);
    });

    const btn = container.querySelector('[data-testid="publish-action-button"]') as HTMLButtonElement;
    await act(async () => {
      btn.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    const err = document.body.querySelector('[data-testid="publish-action-error"]');
    expect(err?.textContent).toBe("endpoint_unreachable");
    expect(document.body.querySelector('[data-testid="publish-action-link"]')).toBeNull();
  });
});
