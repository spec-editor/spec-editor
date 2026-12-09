// @vitest-environment jsdom
/**
 * @implements WID-068
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkspaceView } from "../WorkspaceView";

const { callToolJson, mcp } = vi.hoisted(() => {
  const callToolJson = vi.fn();
  return { callToolJson, mcp: { callToolJson } };
});

vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

async function mount() {
  await act(async () => {
    root = createRoot(container);
    root.render(<WorkspaceView selectedId={null} onSelect={() => {}} setViewMode={() => {}} window="24h" />);
  });
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

/** Stubs `window.matchMedia` for the `(min-width: 768px)` query
 * `useIsTabletViewport` listens on, returning a handle to flip `matches`
 * and fire the registered `change` listener — jsdom has no real layout
 * engine, so this is the only way to exercise the tablet/phone branches. */
function stubMatchMedia(initialMatches: boolean) {
  let matches = initialMatches;
  const listeners = new Set<() => void>();
  window.matchMedia = vi.fn().mockReturnValue({
    get matches() {
      return matches;
    },
    media: "(min-width: 768px)",
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  }) as unknown as typeof window.matchMedia;
  return {
    setMatches(next: boolean) {
      matches = next;
      listeners.forEach((listener) => listener());
    },
  };
}

beforeEach(() => {
  callToolJson.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  window.history.replaceState(null, "", "/");
});

describe("WorkspaceView remote tab (WID-068)", () => {
  it("mounts RemoteControlPanel, fed by the remote_control_session_url system command, when ?tab=remote is deep-linked", async () => {
    window.history.replaceState(null, "", "/?view=workspace&tab=remote");
    const url = "https://claude.ai/code/session/abc123";
    callToolJson.mockResolvedValue({ status: "ok", url });
    await mount();
    await flush();

    expect(callToolJson).toHaveBeenCalledWith("spec_editor_system", {
      command: "remote_control_session_url",
    });

    const panel = container.querySelector('[data-testid="workspace-panel-remote"] [data-testid="remote-control-panel"]');
    expect(panel).not.toBeNull();
    expect(panel!.getAttribute("data-spec-id")).toBe("WID-068");

    const link = container.querySelector('[data-testid="remote-control-link"]') as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(url);
  });

  it("switches to the remote tab and mounts the panel on click, without a page reload", async () => {
    window.history.replaceState(null, "", "/?view=workspace");
    callToolJson.mockResolvedValue({ status: "ok", url: null });
    await mount();
    await flush();

    expect(container.querySelector('[data-testid="workspace-panel-remote"]')).toBeNull();

    const remoteTab = container.querySelector('[data-testid="workspace-tab-remote"]') as HTMLButtonElement;
    await act(async () => {
      remoteTab.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await flush();

    expect(container.querySelector('[data-testid="workspace-panel-remote"] [data-testid="remote-control-empty"]')).not.toBeNull();
    expect(window.location.search).toContain("tab=remote");
  });
});

function touchEvent(type: string, x: number, y: number) {
  const event = new Event(type, { bubbles: true });
  const point = { clientX: x, clientY: y };
  Object.defineProperty(event, "touches", { value: [point] });
  Object.defineProperty(event, "changedTouches", { value: [point] });
  return event;
}

describe("WorkspaceView tablet layout (SCR-020)", () => {
  it("mounts only the primary panel below the 768px breakpoint", async () => {
    stubMatchMedia(false);
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
    callToolJson.mockResolvedValue({ elements: [] });
    await mount();
    await flush();

    expect(container.querySelector(".workspace-panel-primary")).not.toBeNull();
    expect(container.querySelector(".workspace-panel-secondary")).toBeNull();
  });

  it("mounts the primary and the next-tab secondary panel side by side at ≥768px", async () => {
    stubMatchMedia(true);
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
    callToolJson.mockResolvedValue({ elements: [] });
    await mount();
    await flush();

    const primary = container.querySelector(".workspace-panel-primary [data-testid='workspace-panel-stand']");
    const secondary = container.querySelector(".workspace-panel-secondary [data-testid='workspace-panel-files']");
    expect(primary).not.toBeNull();
    expect(secondary).not.toBeNull();
  });
});

describe("WorkspaceView swipe gesture (SCR-020)", () => {
  it("switches to the next tab on a leftward swipe over the panels area, updating the URL", async () => {
    stubMatchMedia(false);
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
    callToolJson.mockResolvedValue({ elements: [] });
    await mount();
    await flush();

    const panels = container.querySelector('[data-testid="workspace-panels"]')!;
    await act(async () => {
      panels.dispatchEvent(touchEvent("touchstart", 300, 100));
      panels.dispatchEvent(touchEvent("touchend", 200, 100));
    });

    expect(container.querySelector('[data-testid="workspace-tab-files"]')?.getAttribute("aria-selected")).toBe(
      "true",
    );
    expect(window.location.search).toContain("tab=files");
  });

  it("switches to the previous tab on a rightward swipe", async () => {
    stubMatchMedia(false);
    window.history.replaceState(null, "", "/?view=workspace&tab=files");
    callToolJson.mockResolvedValue({ elements: [] });
    await mount();
    await flush();

    const panels = container.querySelector('[data-testid="workspace-panels"]')!;
    await act(async () => {
      panels.dispatchEvent(touchEvent("touchstart", 200, 100));
      panels.dispatchEvent(touchEvent("touchend", 300, 100));
    });

    expect(window.location.search).toContain("tab=stand");
  });

  it("ignores a mostly-vertical drag (a scroll, not a swipe)", async () => {
    stubMatchMedia(false);
    window.history.replaceState(null, "", "/?view=workspace&tab=stand");
    callToolJson.mockResolvedValue({ elements: [] });
    await mount();
    await flush();

    const panels = container.querySelector('[data-testid="workspace-panels"]')!;
    await act(async () => {
      panels.dispatchEvent(touchEvent("touchstart", 300, 100));
      panels.dispatchEvent(touchEvent("touchend", 260, 300));
    });

    expect(window.location.search).toContain("tab=stand");
  });
});
