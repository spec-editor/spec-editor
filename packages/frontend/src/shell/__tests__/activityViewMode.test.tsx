// @vitest-environment jsdom
/**
 * CON-017: the per-agent "trajectory / details" activity feed view mode —
 * defaults to "trajectory", is independent per agent, persists for the
 * session via sessionStorage, and restores on a later read (simulating
 * reopening the same agent) without any store ever performing a network
 * call.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  DEFAULT_ACTIVITY_VIEW_MODE,
  getActivityViewMode,
  setActivityViewMode,
  useActivityViewMode,
} from "../activityViewMode";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  window.sessionStorage.clear();
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("getActivityViewMode / setActivityViewMode", () => {
  it("defaults to trajectory for an agent never set", () => {
    expect(getActivityViewMode("agent-1")).toBe("trajectory");
    expect(DEFAULT_ACTIVITY_VIEW_MODE).toBe("trajectory");
  });

  it("keeps modes independent per agent", () => {
    setActivityViewMode("agent-1", "details");
    expect(getActivityViewMode("agent-1")).toBe("details");
    expect(getActivityViewMode("agent-2")).toBe("trajectory");
  });

  it("persists the mode in sessionStorage, keyed by agentId", () => {
    setActivityViewMode("agent-3", "details");
    expect(window.sessionStorage.getItem("specEditor.activityViewMode.agent-3")).toBe("details");
  });

  it("restores a previously saved mode on the next read (reopening the agent)", () => {
    setActivityViewMode("agent-4", "details");
    // Simulate a fresh read path (a new component mount) by reading straight
    // from the selector again — the in-memory cache already holds it, and a
    // cold read would come from sessionStorage instead.
    window.sessionStorage.setItem("specEditor.activityViewMode.agent-5", "details");
    expect(getActivityViewMode("agent-5")).toBe("details");
  });
});

function Probe({ agentId }: { agentId: string }) {
  const { mode, setActivityViewMode: setMode } = useActivityViewMode(agentId);
  return (
    <div>
      <span data-testid="mode">{mode}</span>
      <button data-testid="toggle" onClick={() => setMode(mode === "trajectory" ? "details" : "trajectory")}>
        toggle
      </button>
    </div>
  );
}

describe("useActivityViewMode", () => {
  it("re-renders with the new mode when toggled, without touching the network", async () => {
    const originalFetch = globalThis.fetch;
    let fetchCalled = false;
    globalThis.fetch = (() => {
      fetchCalled = true;
      throw new Error("useActivityViewMode must not perform network calls");
    }) as typeof fetch;

    render(<Probe agentId="agent-6" />);
    expect(container.querySelector('[data-testid="mode"]')?.textContent).toBe("trajectory");

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="toggle"]')?.click();
    });
    expect(container.querySelector('[data-testid="mode"]')?.textContent).toBe("details");
    expect(fetchCalled).toBe(false);

    globalThis.fetch = originalFetch;
  });
});
