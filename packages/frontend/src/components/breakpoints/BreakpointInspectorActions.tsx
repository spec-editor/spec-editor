"use client";

/**
 * BreakpointInspectorActions — the Breakpoint Inspector's (WID-020)
 * secondary lifecycle actions. They render from the same action model as the
 * card menu (`shell/breakpointRemoval`), so wording, order and per-state
 * labels mirror CON-002 by construction rather than by being restated here.
 *
 * @implements WID-026 — the Inspector header's secondary 'Remove' action
 * (opens the shared 'Remove breakpoint?' confirmation; writes nothing until
 * confirmed).
 *
 * @implements CON-003 — the inspector's secondary actions: the same two
 * lifecycle actions as the card menu, in the same order and with the same
 * per-state labels, rendered as visually subordinate buttons in the header
 * area (never inline with the binding-candidate rows, so they cannot be
 * mistaken for a binding decision) and disabled together while a lifecycle
 * request is in flight.
 *
 * @implements CON-005 — the obsolete-toggle as a secondary action here: its
 * label is re-resolved from the breakpoint's current `lifecycle_state` by
 * `lifecycleToggleLabel()` on every render, so it reads "Restore" as soon as
 * the breakpoint is obsolete, and activating it dispatches the SAME
 * `onObsoleteToggle` handler the card menu dispatches, with the breakpoint id
 * and the activated button — the node focus returns to when the action
 * finishes.
 */

import { breakpointInspectorActions, type BreakpointSummary } from "@/shell/breakpointRemoval";
import { obsoleteToggleRequest, type ObsoleteToggleHandler } from "@/shell/breakpointObsoleteToggle";

export interface BreakpointInspectorActionsProps {
  breakpoint: BreakpointSummary;
  /** CON-005's action handler, the same one the card menu dispatches to. */
  onObsoleteToggle: ObsoleteToggleHandler;
  /** CON-006's entry point: opens the removal confirmation, writes nothing. */
  onRemove: (breakpoint: BreakpointSummary, trigger: HTMLElement) => void;
  /** A lifecycle write is in flight — both actions are disabled. */
  busy?: boolean;
}

export function BreakpointInspectorActions({
  breakpoint,
  onObsoleteToggle,
  onRemove,
  busy = false,
}: BreakpointInspectorActionsProps) {
  // Labels are read on every render, so they follow lifecycle_state.
  const actions = breakpointInspectorActions(breakpoint);

  function activate(actionId: string, element: HTMLButtonElement) {
    if (actionId === "lifecycle-toggle") {
      onObsoleteToggle(obsoleteToggleRequest(breakpoint, "inspector", element));
    } else {
      onRemove(breakpoint, element);
    }
  }

  return (
    <div className="bp-inspector-actions" data-spec-id="CON-003">
      {actions.map((action) => {
        // One set of props, two call sites: `data-spec-id` has to be a
        // literal for the REQ-006 lint check to read it, and only the
        // reversible entry is CON-005.
        const props = {
          type: "button" as const,
          className: action.className,
          disabled: busy,
          "data-testid": `bp-inspector-${action.id}`,
          onClick: (e: React.MouseEvent<HTMLButtonElement>) => activate(action.id, e.currentTarget),
          children: action.label,
        };
        return action.id === "lifecycle-toggle" ? (
          <button
            key={action.id}
            {...props}
            data-spec-id="CON-005"
            data-tip="Changes this breakpoint's lifecycle state. Nothing is deleted, and it can be undone."
          />
        ) : (
          <button
            key={action.id}
            {...props}
            data-tip="Detaches this breakpoint from the board, after a confirmation."
          />
        );
      })}
    </div>
  );
}
