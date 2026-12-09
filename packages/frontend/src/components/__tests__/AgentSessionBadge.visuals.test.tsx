// @vitest-environment jsdom
/**
 * WID-049 / WID-015 — the state -> icon/colour/tooltip mapping itself.
 *
 * `AgentSessionBadge` is the ONE place that decides what a session state
 * looks like: the Agents inspector (SCR-014) mounts it next to the agent's
 * name, and the sidebar's Agents tree mounts the very same component on
 * each agent row (only the word is hidden there, by CSS). So this table is
 * what "the same state looks the same everywhere" actually means, and a
 * second icon set appearing anywhere is a defect.
 *
 * The sibling `AgentSessionBadge.test.tsx` drives the badge through the
 * live store and asserts the transitions; this file pins the mapping down
 * directly — each of ENT-012's six states plus the `notResponding` flag,
 * with its icon, its colour and its tooltip text.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { AgentSessionBadge } from "../AgentSessionBadge";
import type { AgentSessionState, AgentSessionStateValue } from "@/domain/agent-session-state";
import { colors } from "@/styles/theme";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const LAST_ACTIVITY = "2026-09-26T10:00:05.000Z";

function sessionState(over: Partial<AgentSessionState> = {}): AgentSessionState {
  return {
    agentId: "coder",
    sessionId: "run-1",
    state: "active",
    startedAt: "2026-09-26T10:00:00.000Z",
    lastActivityAt: LAST_ACTIVITY,
    lastEventType: "action",
    notResponding: false,
    ...over,
  };
}

/** What one mounted badge says about the state it was given. */
interface RenderedVisual {
  icon: string;
  label: string;
  color: string;
  tooltip: string;
  dataState: string;
  notResponding: string;
}

let container: HTMLDivElement;
let root: Root;

function renderBadge(state: AgentSessionState): RenderedVisual {
  act(() => {
    root.render(<AgentSessionBadge state={state} />);
  });
  const badge = container.querySelector<HTMLElement>('[data-testid="agent-session-badge"]');
  if (!badge) throw new Error("AgentSessionBadge did not render");
  return {
    icon: badge.querySelector(".agent-session-badge-icon")?.textContent ?? "",
    label: badge.querySelector(".agent-session-badge-label")?.textContent ?? "",
    color: badge.style.color,
    tooltip: badge.getAttribute("title") ?? "",
    dataState: badge.getAttribute("data-state") ?? "",
    notResponding: badge.getAttribute("data-not-responding") ?? "",
  };
}

/** The theme's colours are hex; jsdom normalises `style.color` to `rgb(...)`,
 * so expectations go through the same normalisation instead of hard-coding
 * a second spelling of the same colour. */
function asRendered(color: string): string {
  const probe = document.createElement("span");
  probe.style.color = color;
  return probe.style.color;
}

interface ExpectedVisual {
  icon: string;
  label: string;
  color: string;
}

/** ENT-012's six states, each with the icon/label/colour the requirement
 * asks the inspector AND the tree to show for it. */
const EXPECTED: Record<AgentSessionStateValue, ExpectedVisual> = {
  pending: { icon: "⏸", label: "pending", color: colors.text.muted },
  active: { icon: "▶", label: "working", color: colors.accent.success },
  awaitingInput: { icon: "❓", label: "awaiting reply", color: colors.accent.primary },
  error: { icon: "⚠", label: "error", color: colors.accent.error },
  complete: { icon: "✅", label: "complete", color: colors.accent.success },
  stale: { icon: "\u{1F480}", label: "stuck", color: colors.accent.error },
};

const NOT_RESPONDING: ExpectedVisual = {
  icon: "⏳",
  label: "unresponsive",
  color: colors.accent.warning,
};

const STATES = Object.keys(EXPECTED) as AgentSessionStateValue[];

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
  });
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("agent session state -> icon/colour/tooltip (WID-049, reused by WID-015)", () => {
  it.each(STATES)("maps %s to its own icon, label and colour", (state) => {
    const expected = EXPECTED[state];
    const visual = renderBadge(sessionState({ state }));

    expect(visual.icon).toBe(expected.icon);
    expect(visual.label).toBe(expected.label);
    expect(visual.color).toBe(asRendered(expected.color));
    expect(visual.dataState).toBe(state);
    expect(visual.notResponding).toBe("false");
  });

  it("gives every state, and the not-responding flag, a distinguishable icon", () => {
    const icons = STATES.map((state) => renderBadge(sessionState({ state })).icon);
    icons.push(renderBadge(sessionState({ notResponding: true })).icon);

    expect(new Set(icons).size).toBe(icons.length);
  });

  it.each(["active", "awaitingInput"] as const)(
    "renders the not-responding flag on top of %s without losing the state",
    (state) => {
      const visual = renderBadge(sessionState({ state, notResponding: true }));

      expect(visual.icon).toBe(NOT_RESPONDING.icon);
      expect(visual.label).toBe(NOT_RESPONDING.label);
      expect(visual.color).toBe(asRendered(NOT_RESPONDING.color));
      // The state itself is still what it was — the flag decorates it.
      expect(visual.dataState).toBe(state);
      expect(visual.notResponding).toBe("true");
    },
  );

  it("lets stale win over the not-responding flag", () => {
    const visual = renderBadge(sessionState({ state: "stale", notResponding: true }));

    expect(visual.icon).toBe(EXPECTED.stale.icon);
    expect(visual.label).toBe(EXPECTED.stale.label);
    expect(visual.color).toBe(asRendered(EXPECTED.stale.color));
  });

  it("names the last activity and the last event type in the tooltip", () => {
    const visual = renderBadge(sessionState({ lastEventType: "elicitation" }));

    expect(visual.tooltip).toBe(
      `Last activity: ${new Date(LAST_ACTIVITY).toLocaleString()} · elicitation`,
    );
  });

  it("names just the last activity when the event type is unknown", () => {
    const visual = renderBadge(sessionState({ lastEventType: undefined }));

    expect(visual.tooltip).toBe(`Last activity: ${new Date(LAST_ACTIVITY).toLocaleString()}`);
  });

  it("says so in the tooltip when the session has produced no activity yet", () => {
    const visual = renderBadge(
      sessionState({ state: "pending", lastActivityAt: undefined, lastEventType: undefined }),
    );

    expect(visual.tooltip).toBe("No activity yet");
  });
});
