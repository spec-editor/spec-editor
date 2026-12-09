// @vitest-environment jsdom
/**
 * WID-015: the per-agent session state the Agents tree renders is pushed
 * by the live journal stream — a new record recomputes it with no manual
 * refresh, and so does the `notResponding` threshold passing with no
 * record at all.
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

const { useAgentSessionStates } = await import("../useAgentSessionStates");

let container: HTMLDivElement;
let root: Root | undefined;
let latest: Record<string, { state: string; lastActivityAt?: string; notResponding: boolean }> = {};

function Probe() {
  latest = useAgentSessionStates() as typeof latest;
  return null;
}

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

function emit(event: Partial<JournalSseEvent> & { kind: string; ts: string }) {
  act(() => {
    sseCallbacks.onJournalEvent?.({
      seq: 1,
      elements: [],
      agent: "coder",
      run_id: "run-1",
      ...event,
    } as JournalSseEvent);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-26T10:00:00.000Z"));
  container = document.createElement("div");
  document.body.appendChild(container);
  latest = {};
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("useAgentSessionStates", () => {
  it("starts empty and stays empty for records that name no session", () => {
    render(<Probe />);
    expect(latest).toEqual({});
    emit({ kind: "element/changed", ts: "2026-09-26T10:00:00.000Z" });
    expect(latest).toEqual({});
  });

  it("pushes the derived state to the consumer on each new record", () => {
    render(<Probe />);
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    expect(latest.coder).toMatchObject({ state: "pending", notResponding: false });

    vi.setSystemTime(new Date("2026-09-26T10:00:03.000Z"));
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:03.000Z" });
    expect(latest.coder).toMatchObject({
      state: "active",
      lastActivityAt: "2026-09-26T10:00:03.000Z",
      notResponding: false,
    });

    vi.setSystemTime(new Date("2026-09-26T10:00:04.000Z"));
    emit({ kind: "escalation/human", ts: "2026-09-26T10:00:04.000Z" });
    expect(latest.coder).toMatchObject({ state: "awaitingInput" });

    vi.setSystemTime(new Date("2026-09-26T10:00:05.000Z"));
    emit({ kind: "run/end", ts: "2026-09-26T10:00:05.000Z", payload: { outcome: "success" } });
    expect(latest.coder).toMatchObject({ state: "complete", notResponding: false });
  });

  it("raises notResponding on its own timer, with no further record", () => {
    render(<Probe />);
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });
    expect(latest.coder.notResponding).toBe(false);

    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(latest.coder).toMatchObject({ state: "active", notResponding: true });
  });

  it("keeps one entry per agent, following the newest session", () => {
    render(<Probe />);
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    emit({ kind: "run/start", ts: "2026-09-26T10:00:01.000Z", run_id: "run-2" });
    emit({ kind: "run/start", ts: "2026-09-26T10:00:02.000Z", agent: "analyst", run_id: "run-3" });

    expect(Object.keys(latest).sort()).toEqual(["analyst", "coder"]);
    expect((latest.coder as unknown as { sessionId: string }).sessionId).toBe("run-2");
  });
});
