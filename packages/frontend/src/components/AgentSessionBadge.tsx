"use client";

/**
 * @implements WID-049
 *
 * Session-state indicator for the Agents inspector (SCR-014): an icon +
 * human-readable label next to the agent's name, derived from
 * `AgentSessionState` (ENT-012). Purely presentational — takes the already
 * -derived state as a prop so it renders identically wherever it's mounted
 * (the inspector here, the delivery board's cards, and the Agents tree's
 * WID-015), which is the point: the same state must look the same
 * everywhere.
 *
 * `notResponding` is rendered as its own label/icon on top of whichever
 * state it's set on (`active` or `awaitingInput` — ENT-012 keeps it a flag,
 * not a separate state value) so a session that has gone quiet reads as
 * uiText("sessionUnresponsive") regardless of what it was doing when it stopped. Once a
 * session reaches `stale`, that state wins over the flag — uiText("sessionStale") is
 * strictly worse than uiText("sessionUnresponsive"), not a variant of it.
 */
import { colors } from "@/styles/theme";
import type { AgentSessionState, AgentSessionStateValue } from "@/domain/agent-session-state";
import { uiText } from "@/config/uiPresentation";

export interface AgentSessionBadgeProps {
  state: AgentSessionState;
  className?: string;
}

interface BadgeVisual {
  icon: string;
  label: string;
  color: string;
}

const VISUAL_BY_STATE: Record<AgentSessionStateValue, BadgeVisual> = {
  pending: { icon: "⏸", label: uiText("sessionPending"), color: colors.text.muted },
  active: { icon: "▶", label: uiText("sessionActive"), color: colors.accent.success },
  awaitingInput: { icon: "❓", label: uiText("sessionAwaitingInput"), color: colors.accent.primary },
  error: { icon: "⚠", label: uiText("sessionError"), color: colors.accent.error },
  complete: { icon: "✅", label: uiText("sessionComplete"), color: colors.accent.success },
  stale: { icon: "\u{1F480}", label: uiText("sessionStale"), color: colors.accent.error },
};

const NOT_RESPONDING_VISUAL: BadgeVisual = {
  icon: "⏳",
  label: uiText("sessionUnresponsive"),
  color: colors.accent.warning,
};

function visualFor(state: AgentSessionState): BadgeVisual {
  if (state.state === "stale") {
    return VISUAL_BY_STATE.stale;
  }
  if (state.notResponding) {
    return NOT_RESPONDING_VISUAL;
  }
  return VISUAL_BY_STATE[state.state];
}

function formatTooltip(state: AgentSessionState): string {
  if (!state.lastActivityAt) {
    return uiText("activityEmpty");
  }
  const time = new Date(state.lastActivityAt).toLocaleString();
  return state.lastEventType
    ? uiText("sessionLastActivityWithType", { time, type: state.lastEventType })
    : uiText("sessionLastActivity", { time });
}

export function AgentSessionBadge({ state, className }: AgentSessionBadgeProps) {
  const visual = visualFor(state);

  return (
    <span
      className={`agent-session-badge agent-session-badge-${state.state} ${className || ""}`}
      data-spec-id="WID-049"
      data-testid="agent-session-badge"
      data-state={state.state}
      data-not-responding={state.notResponding ? "true" : "false"}
      title={formatTooltip(state)}
      style={{ color: visual.color }}
    >
      <span className="agent-session-badge-icon" aria-hidden="true">
        {visual.icon}
      </span>
      <span className="agent-session-badge-label">{visual.label}</span>
    </span>
  );
}
