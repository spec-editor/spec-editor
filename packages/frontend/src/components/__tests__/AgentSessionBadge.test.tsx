// @vitest-environment jsdom
/**
 * WID-049 integration test: the session-state indicator, mounted next to
 * an agent's name the way it will be in the Agents inspector (SCR-014),
 * fed a live sequence of journal-style events through
 * `AgentSessionStateStore` while fake timers stand in for wall-clock time.
 * Covers: active, awaitingInput, notResponding (>= 10s idle), stale
 * (>= 30 min idle), the tooltip's last-activity/last-event-type content,
 * and that every transition updates the same mounted DOM subtree — no
 * remount, i.e. no page reload.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentSessionBadge } from "../AgentSessionBadge";
import { AgentSessionStateStore } from "@/domain/agent-session-state-store";
import type { AgentSessionEvent, AgentSessionEventType } from "@/domain/derive-agent-session-state";
import { useAgentSessionState } from "@/shell/useAgentSessionState";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const AGENT = "coder-1";
const SESSION = "session-1";
const T0 = "2026-09-25T00:00:00.000Z";

/** Stands in for the inspector header: agent name + the WID-049 indicator, wired live to the store. */
function AgentInspectorHeader({ store }: { store: AgentSessionStateStore }) {
  const state = useAgentSessionState(store, AGENT, SESSION);
  return (
    <div className="agent-inspector-header">
      <span className="agent-inspector-name">{AGENT}</span>
      {state && <AgentSessionBadge state={state} />}
    </div>
  );
}

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

function eventNow(type: AgentSessionEventType, exitCode?: number): AgentSessionEvent {
  return {
    agentId: AGENT,
    sessionId: SESSION,
    timestamp: new Date().toISOString(),
    type,
    ...(exitCode !== undefined ? { exitCode } : {}),
  };
}

function badge(): HTMLElement | null {
  return container.querySelector('[data-testid="agent-session-badge"]');
}

function badgeState(): string | null {
  return badge()?.getAttribute("data-state") ?? null;
}

function badgeLabel(): string | undefined {
  return badge()?.querySelector(".agent-session-badge-label")?.textContent ?? undefined;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date(T0));
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("Agent session indicator (WID-049)", () => {
  it("shows no badge before the session has produced any state", () => {
    const store = new AgentSessionStateStore();
    render(<AgentInspectorHeader store={store} />);
    expect(badge()).toBeNull();
  });

  it("tracks active -> awaitingInput -> notResponding -> stale in place as events and time arrive", () => {
    const store = new AgentSessionStateStore();
    render(<AgentInspectorHeader store={store} />);
    const headerNode = container.querySelector(".agent-inspector-header");

    act(() => {
      store.ingest(eventNow("started"));
    });
    expect(badgeState()).toBe("pending");
    expect(badgeLabel()).toBe("pending");

    act(() => {
      vi.advanceTimersByTime(100);
      store.ingest(eventNow("thought"));
    });
    expect(badgeState()).toBe("active");
    expect(badgeLabel()).toBe("working");

    act(() => {
      vi.advanceTimersByTime(100);
      store.ingest(eventNow("elicitation"));
    });
    expect(badgeState()).toBe("awaitingInput");
    expect(badgeLabel()).toBe("awaiting reply");

    // Same DOM subtree throughout so far — an in-place update, not a reload.
    expect(container.querySelector(".agent-inspector-header")).toBe(headerNode);

    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(badgeLabel()).toBe("unresponsive");
    expect(badge()?.getAttribute("data-not-responding")).toBe("true");
    expect(badge()?.getAttribute("title")).toContain("elicitation");

    act(() => {
      vi.advanceTimersByTime(30 * 60 * 1000 - 10_000);
    });
    expect(badgeState()).toBe("stale");
    expect(badgeLabel()).toBe("stuck");

    expect(container.querySelector(".agent-inspector-header")).toBe(headerNode);
  });

  it("shows the error state and no longer updates once the session ends non-zero", () => {
    const store = new AgentSessionStateStore();
    render(<AgentInspectorHeader store={store} />);

    act(() => {
      store.ingest(eventNow("started"));
      vi.advanceTimersByTime(10);
      store.ingest(eventNow("action"));
      vi.advanceTimersByTime(10);
      store.ingest(eventNow("ended", 1));
    });
    expect(badgeState()).toBe("error");
    expect(badgeLabel()).toBe("error");

    act(() => {
      vi.advanceTimersByTime(60 * 60 * 1000);
    });
    expect(badgeState()).toBe("error");
    expect(badgeLabel()).toBe("error");
  });

  it("shows the complete state for a clean exit", () => {
    const store = new AgentSessionStateStore();
    render(<AgentInspectorHeader store={store} />);

    act(() => {
      store.ingest(eventNow("started"));
      vi.advanceTimersByTime(10);
      store.ingest(eventNow("response"));
      vi.advanceTimersByTime(10);
      store.ingest(eventNow("ended", 0));
    });
    expect(badgeState()).toBe("complete");
    expect(badgeLabel()).toBe("complete");
  });
});
