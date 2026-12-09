"use client";

/**
 * @implements CON-017
 *
 * "Trajectory / details" switch for the agent activity feed (WID-050,
 * SCR-014). Meant to sit directly above that feed. A controlled component:
 * all state lives in `shell/activityViewMode.ts` (per-agent, session-scoped)
 * via `useActivityViewMode`, so this component and the feed it sits above
 * always agree on the current mode without a prop threaded between them,
 * and switching never touches the network or the feed's scroll position.
 *
 * Standard WAI-ARIA radiogroup pattern: `role="radiogroup"` of two
 * `role="radio"` options with roving tabindex — Left/Up and Right/Down move
 * both focus and selection between the two options, Home/End jump to the
 * first/last one.
 */
import { useCallback, type KeyboardEvent } from "react";
import { type ActivityViewMode, useActivityViewMode } from "@/shell/activityViewMode";
import { uiText } from "@/config/uiPresentation";

export interface ActivityViewModeToggleProps {
  agentId: string;
  className?: string;
}

const OPTIONS: ReadonlyArray<{ mode: ActivityViewMode; label: string }> = [
  { mode: "trajectory", label: uiText("activityModeTrajectory") },
  { mode: "details", label: uiText("activityModeDetails") },
];

export function ActivityViewModeToggle({ agentId, className }: ActivityViewModeToggleProps) {
  const { mode, setActivityViewMode } = useActivityViewMode(agentId);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      const index = OPTIONS.findIndex((o) => o.mode === mode);
      let nextIndex: number;
      switch (event.key) {
        case "ArrowRight":
        case "ArrowDown":
          nextIndex = (index + 1) % OPTIONS.length;
          break;
        case "ArrowLeft":
        case "ArrowUp":
          nextIndex = (index - 1 + OPTIONS.length) % OPTIONS.length;
          break;
        case "Home":
          nextIndex = 0;
          break;
        case "End":
          nextIndex = OPTIONS.length - 1;
          break;
        default:
          return;
      }
      event.preventDefault();
      setActivityViewMode(OPTIONS[nextIndex].mode);
    },
    [mode, setActivityViewMode],
  );

  return (
    <div
      className={`activity-view-mode-toggle ${className || ""}`}
      role="radiogroup"
      aria-label={uiText("activityModeLabel")}
      data-spec-id="CON-017"
      data-testid="activity-view-mode-toggle"
      onKeyDown={handleKeyDown}
    >
      {OPTIONS.map(({ mode: optionMode, label }) => {
        const selected = mode === optionMode;
        return (
          <button
            key={optionMode}
            type="button"
            role="radio"
            aria-checked={selected}
            tabIndex={selected ? 0 : -1}
            className={`activity-view-mode-option ${selected ? "active" : ""}`}
            data-testid={`activity-view-mode-option-${optionMode}`}
            onClick={() => setActivityViewMode(optionMode)}
          >
            {label}
          </button>
        );
      })}
    </div>
  );
}
