// @vitest-environment jsdom
/**
 * WID-050: the typed activity feed in the Agents inspector's Log tab —
 * per-type rendering, an action's result collapsed with its call, an
 * empty state with no entries, and auto-scroll to newly appended entries.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { AgentActivityFeed } from "../AgentActivityFeed";
import type { ActivityEntry } from "@/domain/agent-activity";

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

const ENTRIES: ActivityEntry[] = [
  { eventId: "e1", timestamp: "2026-01-01T00:00:00.000Z", ephemeral: false, type: "thought", text: "thinking it over" },
  {
    eventId: "e2",
    timestamp: "2026-01-01T00:00:01.000Z",
    ephemeral: false,
    type: "action",
    toolName: "search",
    args: { q: "x" },
    result: { eventId: "e2", timestamp: "2026-01-01T00:00:02.000Z", ephemeral: false, output: { hits: 3 } },
  },
  { eventId: "e3", timestamp: "2026-01-01T00:00:03.000Z", ephemeral: false, type: "elicitation", prompt: "which one?" },
  { eventId: "e4", timestamp: "2026-01-01T00:00:04.000Z", ephemeral: false, type: "response", text: "done" },
  { eventId: "e5", timestamp: "2026-01-01T00:00:05.000Z", ephemeral: false, type: "error", message: "boom" },
];

describe("AgentActivityFeed", () => {
  it("shows the empty state when there is no activity yet", () => {
    render(<AgentActivityFeed agentId="agent-1" entries={[]} />);
    expect(container.querySelector(".empty-state")).not.toBeNull();
    expect(container.querySelector('[data-testid="agent-activity-feed-list"]')).toBeNull();
  });

  it("renders every entry type in chronological order with its own header", () => {
    render(<AgentActivityFeed agentId="agent-2" entries={ENTRIES} />);
    const rows = container.querySelectorAll(".activity-entry");
    expect(rows).toHaveLength(5);
    expect([...rows].map((r) => r.className)).toEqual([
      "activity-entry activity-entry-thought",
      "activity-entry activity-entry-action",
      "activity-entry activity-entry-elicitation",
      "activity-entry activity-entry-response",
      "activity-entry activity-entry-error",
    ]);
  });

  it("renders a distinct icon and header title per entry type", () => {
    render(<AgentActivityFeed agentId="agent-icons" entries={ENTRIES} />);
    const expected: Record<string, { icon: string; title: string }> = {
      e1: { icon: "\u{1F4AD}", title: "Thought" },
      e2: { icon: "\u{1F527}", title: "Action: search" },
      e3: { icon: "\u{2753}", title: "Clarification" },
      e4: { icon: "\u{1F4AC}", title: "Response" },
      e5: { icon: "\u{26A0}\u{FE0F}", title: "Error" },
    };
    for (const [eventId, { icon, title }] of Object.entries(expected)) {
      const row = container.querySelector(`[data-testid="activity-entry-${eventId}"]`);
      expect(row?.querySelector(".activity-entry-icon")?.textContent).toBe(icon);
      expect(row?.querySelector(".activity-entry-title")?.textContent).toBe(title);
    }
  });

  it("renders an action's result as a collapsed block under its call", () => {
    render(<AgentActivityFeed agentId="agent-3" entries={ENTRIES} />);
    const details = container.querySelector('[data-testid="activity-entry-e2"] details.activity-entry-result');
    expect(details).not.toBeNull();
    expect((details as HTMLDetailsElement).open).toBe(false);
    expect(details?.textContent).toContain("hits");
  });

  it("toggles an action's collapsed result open when its summary is clicked", () => {
    render(<AgentActivityFeed agentId="agent-toggle" entries={ENTRIES} />);
    const details = container.querySelector(
      '[data-testid="activity-entry-e2"] details.activity-entry-result',
    ) as HTMLDetailsElement;
    const summary = details.querySelector("summary") as HTMLElement;
    expect(details.open).toBe(false);

    act(() => {
      summary.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(details.open).toBe(true);

    act(() => {
      summary.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(details.open).toBe(false);
  });

  it("root carries the WID-050 spec id", () => {
    render(<AgentActivityFeed agentId="agent-4" entries={ENTRIES} />);
    expect(container.querySelector('[data-spec-id="WID-050"]')).not.toBeNull();
  });

  it("scrolls the list to the bottom when new entries are appended", () => {
    render(<AgentActivityFeed agentId="agent-5" entries={ENTRIES.slice(0, 1)} />);
    const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
    Object.defineProperty(list, "scrollHeight", { value: 500, configurable: true });
    list.scrollTop = 0;

    act(() => {
      root!.render(<AgentActivityFeed agentId="agent-5" entries={ENTRIES} />);
    });

    expect(list.scrollTop).toBe(500);
  });

  /** Sets up the metrics `captureAnchor` reads (`scrollHeight`/`clientHeight`
   * are read-only getters in jsdom, so they need `defineProperty`; `scrollTop`
   * is a plain settable property) and fires a `scroll` event so the hook's
   * `nearBottomRef` picks up the new position, the same way a real scroll
   * would. */
  function setScrollPosition(list: HTMLDivElement, scrollTop: number, scrollHeight = 500, clientHeight = 100) {
    Object.defineProperty(list, "scrollHeight", { value: scrollHeight, configurable: true });
    Object.defineProperty(list, "clientHeight", { value: clientHeight, configurable: true });
    list.scrollTop = scrollTop;
    act(() => {
      list.dispatchEvent(new Event("scroll"));
    });
  }

  describe("stickToBottomOnly (WID-067)", () => {
    it("auto-scrolls to the bottom on append while the user is still near the bottom", () => {
      render(<AgentActivityFeed agentId="agent-stick-1" entries={ENTRIES.slice(0, 1)} stickToBottomOnly />);
      const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
      setScrollPosition(list, 400, 500, 100); // 500 - 400 - 100 = 0 < 24: near bottom

      act(() => {
        root!.render(<AgentActivityFeed agentId="agent-stick-1" entries={ENTRIES} stickToBottomOnly />);
      });

      expect(list.scrollTop).toBe(500);
    });

    it("does not auto-scroll on append once the user has scrolled away from the bottom", () => {
      render(<AgentActivityFeed agentId="agent-stick-2" entries={ENTRIES.slice(0, 1)} stickToBottomOnly />);
      const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
      setScrollPosition(list, 0, 500, 100); // 500 - 0 - 100 = 400 >= 24: scrolled up

      act(() => {
        root!.render(<AgentActivityFeed agentId="agent-stick-2" entries={ENTRIES} stickToBottomOnly />);
      });

      expect(list.scrollTop).toBe(0);
    });

    it("resumes auto-scroll once the user scrolls back near the bottom", () => {
      render(<AgentActivityFeed agentId="agent-stick-3" entries={ENTRIES.slice(0, 1)} stickToBottomOnly />);
      const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
      setScrollPosition(list, 0, 500, 100); // scrolled up: auto-scroll off

      act(() => {
        root!.render(<AgentActivityFeed agentId="agent-stick-3" entries={ENTRIES.slice(0, 2)} stickToBottomOnly />);
      });
      expect(list.scrollTop).toBe(0); // still off

      setScrollPosition(list, 476, 500, 100); // 500 - 476 - 100 = -76 < 24: back near the bottom

      act(() => {
        root!.render(<AgentActivityFeed agentId="agent-stick-3" entries={ENTRIES} stickToBottomOnly />);
      });

      expect(list.scrollTop).toBe(500);
    });

    it("without stickToBottomOnly, auto-scrolls on append even after the user scrolled up", () => {
      render(<AgentActivityFeed agentId="agent-stick-4" entries={ENTRIES.slice(0, 1)} />);
      const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
      setScrollPosition(list, 0, 500, 100); // scrolled up, but stickToBottomOnly is off

      act(() => {
        root!.render(<AgentActivityFeed agentId="agent-stick-4" entries={ENTRIES} />);
      });

      expect(list.scrollTop).toBe(500);
    });
  });

  it("keeps the anchor entry in view across a trajectory/details switch, accounting for its new height (CON-017)", async () => {
    render(<AgentActivityFeed agentId="agent-anchor" entries={ENTRIES} />);
    const list = container.querySelector('[data-testid="agent-activity-feed-list"]') as HTMLDivElement;
    const rows = [...container.querySelectorAll<HTMLElement>(".activity-entry")];

    let phase: "before" | "after" = "before";
    const rects: Record<number, { before: [number, number]; after: [number, number] }> = {
      0: { before: [-50, -10], after: [-50, -10] },
      1: { before: [-30, -5], after: [-30, -5] },
      2: { before: [-5, 15], after: [100, 220] }, // anchor: scrolled to its top edge, then grows taller
      3: { before: [15, 35], after: [220, 340] },
      4: { before: [35, 55], after: [340, 460] },
    };
    list.getBoundingClientRect = () => ({ top: 0 }) as unknown as DOMRect;
    rows.forEach((row, i) => {
      row.getBoundingClientRect = () => {
        const [top, bottom] = rects[i][phase];
        return { top, bottom } as unknown as DOMRect;
      };
    });

    // Capture the anchor (entry e3, index 2) while still in trajectory mode.
    act(() => {
      list.dispatchEvent(new Event("scroll"));
    });
    list.scrollTop = 200;

    // Entries above the anchor grow taller once "details" renders.
    phase = "after";
    const detailsButton = container.querySelector<HTMLButtonElement>(
      '[data-testid="activity-view-mode-option-details"]',
    )!;
    await act(async () => {
      detailsButton.click();
    });

    // delta = targetTop(100) - containerTop(0) - anchorOffset(-5) = 105
    expect(list.scrollTop).toBe(305);
  });
});
