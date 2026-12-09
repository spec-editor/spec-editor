// @vitest-environment jsdom
/**
 * WID-043: the indicator a role paused on a provider limit is shown with,
 * mounted the way the Agents inspector (SCR-014) and the compact engine strip
 * mount it and fed the live journal pair COM-088 writes.
 *
 * Covers: the "waiting for the limit to reset until HH:MM" text in the user's local time,
 * the "≈" an estimated reset adds, the tooltip naming provider/model/reason,
 * that the state is its own — neither the `error` badge's nor a blocked
 * element's — and that `provider/resumed` clears it inside the same mounted
 * DOM subtree, i.e. with no remount and so no page reload.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { JournalSseEvent, SseCallbacks } from "@/mcp/useSseEvents";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** The callbacks the hook under test handed `useSseEvents` this render. */
let sseCallbacks: SseCallbacks = {};

vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: (callbacks: SseCallbacks) => {
    sseCallbacks = callbacks;
  },
}));

const { ProviderLimitBadge } = await import("../ProviderLimitBadge");
const { useProviderLimitWaits } = await import("@/shell/useProviderLimitWaits");
const { providerLimitWaitLabel } = await import("@/domain/provider-limit-wait");

const ROLE = "coder";
/** 21:10 local time, whatever the runner's zone is — WID-043 says local. */
const RESET_AT = new Date(2026, 8, 26, 21, 10, 0).toISOString();

let container: HTMLDivElement;
let root: Root | undefined;

/** Stands in for the inspector header: the agent's name + the WID-043 state. */
function AgentInspectorHeader({ compact }: { compact?: boolean }) {
  const waits = useProviderLimitWaits();
  const wait = waits[ROLE];
  return (
    <div className="agent-inspector-header">
      <span className="agent-inspector-name">{ROLE}</span>
      {wait && <ProviderLimitBadge wait={wait} compact={compact} />}
    </div>
  );
}

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

function emit(kind: string, payload: Record<string, string | number | boolean>, seq = 1) {
  act(() => {
    sseCallbacks.onJournalEvent?.({
      seq,
      kind,
      ts: "2026-09-26T18:00:00.000Z",
      elements: [],
      payload,
    } as JournalSseEvent);
  });
}

function rateLimited(overrides: Record<string, string | number | boolean> = {}, seq = 1) {
  emit(
    "provider/rate_limited",
    {
      role: ROLE,
      provider: "claude-code",
      model: "claude-opus-5",
      reason: "session_limit",
      reset_at: RESET_AT,
      paused_until: RESET_AT,
      task_id: "T-1",
      estimated: false,
      ...overrides,
    },
    seq,
  );
}

function badge(): HTMLElement | null {
  return container.querySelector('[data-testid="provider-limit-badge"]');
}

/** The expected "until HH:MM", formatted exactly as the user's locale would. */
function localTime(): string {
  return new Date(RESET_AT).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  sseCallbacks = {};
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

describe("WID-043 waiting-for-reset indicator", () => {
  it("shows nothing until a provider limit pauses the role", () => {
    render(<AgentInspectorHeader />);
    expect(badge()).toBeNull();
  });

  it("names the local reset time once the role is paused", () => {
    render(<AgentInspectorHeader />);
    rateLimited();
    expect(badge()?.textContent).toContain(`waiting for the limit to reset until ${localTime()}`);
  });

  it("marks an estimated reset with «≈» and an exact one without it", () => {
    render(<AgentInspectorHeader />);
    rateLimited({ estimated: true });
    expect(badge()?.textContent).toContain(`until ≈${localTime()}`);
    expect(badge()?.getAttribute("data-estimated")).toBe("true");
  });

  it("puts provider, model and reason in the tooltip", () => {
    render(<AgentInspectorHeader />);
    rateLimited();
    expect(badge()?.getAttribute("title")).toBe("claude-code · claude-opus-5 · session limit");
  });

  it("names each of COM-087's three reasons in words", () => {
    render(<AgentInspectorHeader />);
    rateLimited({ reason: "rate_limit" }, 1);
    expect(badge()?.getAttribute("title")).toContain("rate limit");
    rateLimited({ reason: "overloaded" }, 2);
    expect(badge()?.getAttribute("title")).toContain("provider overloaded");
  });

  it("is its own state, not the error one and not a blocked one", () => {
    render(<AgentInspectorHeader />);
    rateLimited();
    const shown = badge();
    expect(shown?.className).toContain("provider-limit-badge");
    expect(shown?.className).not.toContain("agent-session-badge");
    expect(shown?.textContent).not.toContain("error");
    expect(shown?.textContent).not.toContain("blocked");
    // The theme warning accent (a custom property, never a hex), deliberately not the error red both of those use.
    expect(shown?.style.color).toBe("var(--warning)");
  });

  it("carries its element id for the capture affordance", () => {
    render(<AgentInspectorHeader />);
    rateLimited();
    expect(badge()?.getAttribute("data-spec-id")).toBe("WID-043");
  });

  it("keeps the full text in the tooltip when the engine strip renders it compact", () => {
    render(<AgentInspectorHeader compact />);
    rateLimited();
    const shown = badge();
    expect(shown?.className).toContain("provider-limit-badge-compact");
    expect(shown?.textContent).not.toContain("waiting for the limit to reset");
    expect(shown?.getAttribute("title")).toContain(`waiting for the limit to reset until ${localTime()}`);
    expect(shown?.getAttribute("title")).toContain("session limit");
  });

  it("clears itself on provider/resumed without remounting the header", () => {
    render(<AgentInspectorHeader />);
    const header = container.querySelector(".agent-inspector-header");
    rateLimited();
    expect(badge()).not.toBeNull();

    emit(
      "provider/resumed",
      {
        role: ROLE,
        provider: "claude-code",
        model: "claude-opus-5",
        reason: "session_limit",
        reset_at: RESET_AT,
        resumed_at: "2026-09-26T18:11:00.000Z",
      },
      2,
    );

    expect(badge()).toBeNull();
    expect(container.querySelector(".agent-inspector-header")).toBe(header);
  });

  it("leaves another role's wait alone when one role resumes", () => {
    render(<AgentInspectorHeader />);
    rateLimited();
    emit(
      "provider/resumed",
      {
        role: "tester",
        provider: "claude-code",
        model: "claude-opus-5",
        reason: "session_limit",
        reset_at: RESET_AT,
      },
      2,
    );
    expect(badge()).not.toBeNull();
  });

  it("ignores a journal kind that is not one of the pause pair", () => {
    render(<AgentInspectorHeader />);
    emit("task/failed", { role: ROLE, reason: "session_limit", reset_at: RESET_AT }, 1);
    expect(badge()).toBeNull();
  });

  it("formats the label identically wherever it is rendered", () => {
    expect(
      providerLimitWaitLabel({
        role: ROLE,
        provider: "claude-code",
        model: "claude-opus-5",
        reason: "session_limit",
        resetAt: RESET_AT,
        estimated: false,
      }),
    ).toBe(`waiting for the limit to reset until ${localTime()}`);
  });
});
