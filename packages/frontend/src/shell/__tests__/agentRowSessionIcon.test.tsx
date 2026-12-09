// @vitest-environment jsdom
/**
 * WID-015 — an agent row carries BOTH signals, and it follows the journal.
 *
 * The Agents tree itself is a plugin surface (its own composition, grouping
 * and `data-tip` wiring are tested with it), but everything the row's
 * session icon is made of is the shell's: the live
 * `useAgentSessionStates()` hook and the WID-049 `AgentSessionBadge`. This
 * file mounts exactly that pair the way a row mounts it — health traffic
 * light next to the session icon — and pins down the three things WID-015
 * asks for on the shell side:
 *
 *   - the session icon is shown ALONGSIDE the health light, never instead
 *     of it, with a tooltip naming the state and the last activity;
 *   - a new journal record moves the icon with no manual refresh and no
 *     remount of the row;
 *   - the sidebar row and the Agents inspector render the SAME icon and
 *     colour for the same state, because they render the same component —
 *     which is also what the shell publishes to plugin trees.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentSessionBadge } from "@/components/AgentSessionBadge";
import type { JournalSseEvent, SseCallbacks } from "@/mcp/useSseEvents";
import { installShellGlobal } from "../shellGlobal";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** The callbacks the live hook handed `useSseEvents` this render. */
let sseCallbacks: SseCallbacks = {};

vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: (callbacks: SseCallbacks) => {
    sseCallbacks = callbacks;
  },
}));

const { useAgentSessionStates } = await import("../useAgentSessionStates");

const AGENTS = [
  { key: "coder", name: "Coder", health: "ok" },
  { key: "analyst", name: "Analyst", health: "warn" },
];

/**
 * The shell-side half of a WID-015 agent row: the health traffic light the
 * tree already had, plus the session icon fed by the live hook. Below it,
 * the Agents inspector's header for the same agent — both rendered from
 * the same hook state, so a difference between them is a real difference.
 */
function AgentsSurfaces() {
  const sessionStates = useAgentSessionStates();
  const inspected = sessionStates.coder;
  return (
    <div>
      <div className="agents-tree">
        {AGENTS.map((agent) => {
          const session = sessionStates[agent.key];
          return (
            <button
              key={agent.key}
              className="element-item agents-tree-agent-btn"
              data-testid={`row-${agent.key}`}
            >
              <span
                className="element-dot"
                data-testid={`health-${agent.key}`}
                style={{ background: `var(--${agent.health})` }}
                data-tip={`worker: active · budget: ${agent.health}`}
              />
              {session && (
                <span
                  data-testid={`session-${agent.key}`}
                  style={{ display: "contents" }}
                  data-session-state={session.state}
                  data-not-responding={session.notResponding ? "true" : "false"}
                >
                  <AgentSessionBadge state={session} />
                </span>
              )}
              <span className="element-title">{agent.name}</span>
            </button>
          );
        })}
      </div>
      <div className="agent-inspector-header" data-testid="inspector">
        <span className="agent-inspector-name">Coder</span>
        {inspected && <AgentSessionBadge state={inspected} />}
      </div>
    </div>
  );
}

let container: HTMLDivElement;
let root: Root | undefined;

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

function badgeIn(testId: string): HTMLElement | null {
  return (
    container
      .querySelector(`[data-testid="${testId}"]`)
      ?.querySelector<HTMLElement>('[data-testid="agent-session-badge"]') ?? null
  );
}

function visualOf(badge: HTMLElement) {
  return {
    icon: badge.querySelector(".agent-session-badge-icon")?.textContent ?? "",
    label: badge.querySelector(".agent-session-badge-label")?.textContent ?? "",
    color: badge.style.color,
    tooltip: badge.getAttribute("title") ?? "",
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-26T10:00:00.000Z"));
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
    root.render(<AgentsSurfaces />);
  });
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("agent row session icon (WID-015)", () => {
  it("shows only the health light until the journal says something about the agent", () => {
    expect(container.querySelector('[data-testid="health-coder"]')).not.toBeNull();
    expect(badgeIn("session-coder")).toBeNull();
  });

  it("shows the session icon alongside the health light, with the state's tooltip", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    vi.setSystemTime(new Date("2026-09-26T10:00:03.000Z"));
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:03.000Z" });

    const row = container.querySelector('[data-testid="row-coder"]');
    // Both signals on the one row — they answer different questions.
    expect(row?.querySelector('[data-testid="health-coder"]')).not.toBeNull();
    const badge = badgeIn("session-coder");
    expect(badge).not.toBeNull();

    const visual = visualOf(badge as HTMLElement);
    expect(visual.icon).toBe("▶");
    expect(visual.label).toBe("working");
    expect(visual.tooltip).toBe(
      `Last activity: ${new Date("2026-09-26T10:00:03.000Z").toLocaleString()} · action`,
    );
    expect(
      container.querySelector('[data-testid="session-coder"]')?.getAttribute("data-session-state"),
    ).toBe("active");
  });

  it("keeps a silent agent's row free of a misleading icon", () => {
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });

    expect(badgeIn("session-coder")).not.toBeNull();
    expect(container.querySelector('[data-testid="health-analyst"]')).not.toBeNull();
    expect(badgeIn("session-analyst")).toBeNull();
  });

  it("follows a new journal record with no manual refresh of the row", () => {
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });
    expect(visualOf(badgeIn("session-coder") as HTMLElement).icon).toBe("▶");
    const rowNode = container.querySelector('[data-testid="row-coder"]');

    // The next record arrives over SSE; nothing re-renders the tree by hand
    // and nothing refetches it — the icon still changes.
    vi.setSystemTime(new Date("2026-09-26T10:00:04.000Z"));
    emit({ kind: "escalation/human", ts: "2026-09-26T10:00:04.000Z" });

    const visual = visualOf(badgeIn("session-coder") as HTMLElement);
    expect(visual.icon).toBe("❓");
    expect(visual.label).toBe("awaiting reply");
    expect(
      container.querySelector('[data-testid="session-coder"]')?.getAttribute("data-session-state"),
    ).toBe("awaitingInput");
    // Same row node throughout: an in-place update, not a rebuilt tree.
    expect(container.querySelector('[data-testid="row-coder"]')).toBe(rowNode);
  });

  it("raises not-responding on the row from the clock alone, with no new record", () => {
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });

    act(() => {
      vi.advanceTimersByTime(10_000);
    });

    const visual = visualOf(badgeIn("session-coder") as HTMLElement);
    expect(visual.label).toBe("unresponsive");
    expect(
      container.querySelector('[data-testid="session-coder"]')?.getAttribute("data-not-responding"),
    ).toBe("true");
  });

  it("renders the same icon and colour in the sidebar row and in the inspector", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    vi.setSystemTime(new Date("2026-09-26T10:00:04.000Z"));
    emit({ kind: "escalation/human", ts: "2026-09-26T10:00:04.000Z" });

    const inRow = visualOf(badgeIn("session-coder") as HTMLElement);
    const inInspector = visualOf(badgeIn("inspector") as HTMLElement);
    expect(inRow).toEqual(inInspector);

    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(visualOf(badgeIn("session-coder") as HTMLElement)).toEqual(
      visualOf(badgeIn("inspector") as HTMLElement),
    );
  });

  it("publishes that same badge and hook to a plugin's tree instead of a copy", () => {
    const shell = installShellGlobal();

    expect(shell.ui.AgentSessionBadge).toBe(AgentSessionBadge);
    expect(shell.hooks.useAgentSessionStates).toBe(useAgentSessionStates);
  });
});
