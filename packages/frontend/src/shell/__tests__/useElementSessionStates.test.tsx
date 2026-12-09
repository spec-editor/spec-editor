// @vitest-environment jsdom
/**
 * WID-049 — a board card's session indicator is the SAME state, from the
 * SAME store, as the tree's and the inspector's; only the key differs.
 *
 * The delivery board itself is a plugin surface (its lanes, counts and card
 * markup are tested with it), but what a card's indicator is made of is the
 * shell's: `useElementSessionStates()` and the `AgentSessionBadge`. This
 * file mounts that pair the way a card mounts it and pins down what the
 * per-ELEMENT keying has to get right on top of the per-agent one:
 *
 *   - an element the journal has said nothing about carries no indicator;
 *   - the records that attribute a session to an element (`element/changed`
 *     & co., which carry element ids but say nothing about liveness) and the
 *     records that move the session's state (`run/*`, `tool/*`, which carry
 *     liveness but no element ids) together put the right state on the card;
 *   - a card follows the clock alone, with no new record and no refetch;
 *   - the card and the tree row of the same session render the same badge.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentSessionBadge } from "@/components/AgentSessionBadge";
import type { JournalSseEvent, SseCallbacks } from "@/mcp/useSseEvents";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** The callbacks the live hooks handed `useSseEvents` this render. */
let sseCallbacks: SseCallbacks[] = [];

vi.mock("@/mcp/useSseEvents", () => ({
  useSseEvents: (callbacks: SseCallbacks) => {
    sseCallbacks.push(callbacks);
  },
}));

const { useAgentSessionStates, useElementSessionStates } = await import("../useAgentSessionStates");

const CARDS = ["REQ-001", "REQ-002"];

/**
 * The shell-side half of the two surfaces that must agree: a board card per
 * element, fed by the element-keyed hook, and the Agents tree's row for the
 * agent, fed by the agent-keyed one.
 */
function BoardAndTree() {
  const byElement = useElementSessionStates();
  const byAgent = useAgentSessionStates();
  return (
    <div>
      {CARDS.map((id) => (
        <div key={id} data-testid={`card-${id}`}>
          <span className="pipeline-card-id">{id}</span>
          {byElement[id] && <AgentSessionBadge state={byElement[id]} />}
        </div>
      ))}
      <div data-testid="row-coder">{byAgent.coder && <AgentSessionBadge state={byAgent.coder} />}</div>
    </div>
  );
}

let container: HTMLDivElement;
let root: Root | undefined;

function emit(event: Partial<JournalSseEvent> & { kind: string; ts: string }) {
  act(() => {
    for (const callbacks of sseCallbacks) {
      callbacks.onJournalEvent?.({
        seq: 1,
        elements: [],
        agent: "coder",
        run_id: "run-1",
        ...event,
      } as JournalSseEvent);
    }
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
  sseCallbacks = [];
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
    root.render(<BoardAndTree />);
  });
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.useRealTimers();
});

describe("board card session state (WID-049)", () => {
  it("leaves a card the journal has said nothing about without an indicator", () => {
    expect(container.querySelector('[data-testid="card-REQ-001"]')).not.toBeNull();
    expect(badgeIn("card-REQ-001")).toBeNull();
  });

  it("puts the running session on the card of the element its records name", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    // The kind that names the element says nothing about liveness; the kind
    // that says the agent is alive names no element. Together they are the
    // card's indicator.
    emit({ kind: "element/changed", ts: "2026-09-26T10:00:01.000Z", elements: ["REQ-001"] });
    vi.setSystemTime(new Date("2026-09-26T10:00:03.000Z"));
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:03.000Z" });

    const visual = visualOf(badgeIn("card-REQ-001") as HTMLElement);
    expect(visual.icon).toBe("▶");
    expect(visual.label).toBe("working");
    expect(visual.tooltip).toBe(
      `Last activity: ${new Date("2026-09-26T10:00:03.000Z").toLocaleString()} · action`,
    );
    // The other card is untouched — attribution is per element, not per board.
    expect(badgeIn("card-REQ-002")).toBeNull();
  });

  it("shows the session on an element first named halfway through the run", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });
    expect(badgeIn("card-REQ-002")).toBeNull();

    // No further activity record — only the attribution one. The state the
    // store already derived has to reach the newly claimed card anyway.
    emit({ kind: "element/changed", ts: "2026-09-26T10:00:02.000Z", elements: ["REQ-002"] });

    expect(visualOf(badgeIn("card-REQ-002") as HTMLElement).label).toBe("working");
  });

  it("follows the journal and the clock with no refetch of the board", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    emit({ kind: "element/changed", ts: "2026-09-26T10:00:00.000Z", elements: ["REQ-001"] });
    emit({ kind: "tool/call", ts: "2026-09-26T10:00:00.000Z" });
    const cardNode = container.querySelector('[data-testid="card-REQ-001"]');

    vi.setSystemTime(new Date("2026-09-26T10:00:04.000Z"));
    emit({ kind: "escalation/human", ts: "2026-09-26T10:00:04.000Z" });
    expect(visualOf(badgeIn("card-REQ-001") as HTMLElement).label).toBe("awaiting reply");

    // The clock alone, with no record at all, raises "unresponsive".
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(visualOf(badgeIn("card-REQ-001") as HTMLElement).label).toBe("unresponsive");
    // Same card node throughout: an in-place update, not a rebuilt board.
    expect(container.querySelector('[data-testid="card-REQ-001"]')).toBe(cardNode);
  });

  it("renders the same icon and colour on the card and on the agent's tree row", () => {
    emit({ kind: "run/start", ts: "2026-09-26T10:00:00.000Z" });
    emit({ kind: "element/changed", ts: "2026-09-26T10:00:00.000Z", elements: ["REQ-001"] });
    vi.setSystemTime(new Date("2026-09-26T10:00:04.000Z"));
    emit({ kind: "escalation/human", ts: "2026-09-26T10:00:04.000Z" });

    expect(visualOf(badgeIn("card-REQ-001") as HTMLElement)).toEqual(
      visualOf(badgeIn("row-coder") as HTMLElement),
    );
  });
});
