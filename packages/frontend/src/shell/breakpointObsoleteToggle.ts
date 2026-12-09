/**
 * shell/breakpointObsoleteToggle.ts — the trigger side of the breakpoint
 * "Mark obsolete / Restore" action, shared by its two surfaces: the card
 * menu's first entry (CON-002) and the Breakpoint Inspector's secondary
 * actions (CON-003). One module owns what a single activation carries, so
 * the two surfaces dispatch the same request rather than each inventing one.
 *
 * @implements CON-005 — the trigger and what activating it hands on: the
 * label is resolved from the breakpoint's current `lifecycle_state` by
 * `lifecycleToggleLabel()` on every render (the entries both surfaces render
 * come from `breakpointCardMenuActions()`/`breakpointInspectorActions()`, so
 * the toggle is first in the menu and the label flips with the state), and
 * activating it dispatches ONE request naming the breakpoint id, the toggled
 * value a confirm would write, the surface it came from, and the element that
 * was activated — the node focus returns to when the action finishes.
 *
 * Deliberately not decided here: what a confirmed toggle persists (CON-015)
 * and what a failed write does (CON-016). This module hands the handler
 * everything those need and writes nothing itself.
 *
 * @implements CON-005 — the mandatory confirmation step's copy
 * (`obsoleteToggleConfirmation()`), rendered by `ObsoleteToggleDialog`: it
 * names the breakpoint and the lifecycle state the action moves it to, and
 * says Cancel is the default-focused button. Selecting the trigger only
 * ever reaches this step; the dialog's own `onConfirm` is where a caller
 * wires in the persistence action (CON-015) — nothing here calls it.
 */

import { resolveObsoleteToggleTarget } from "./breakpointObsoleteToggleOutcome";
import {
  CANCEL_LABEL,
  lifecycleToggleLabel,
  type BreakpointLifecycleState,
  type BreakpointSummary,
} from "./breakpointRemoval";

/** Which of CON-005's two surfaces the activation came from. */
export type ObsoleteToggleSurface = "card-menu" | "inspector";

export interface ObsoleteToggleRequest {
  /** The breakpoint whose `lifecycle_state` (FIE-022) the action writes. */
  breakpointId: string;
  /** The state the breakpoint is in now — the one a cancel leaves in place. */
  currentState: BreakpointLifecycleState;
  /** The toggled value a confirmed action writes: the whole change. */
  targetState: BreakpointLifecycleState;
  surface: ObsoleteToggleSurface;
  /** The activated menu item / button. Kept so focus can go back to the
   * invoking trigger once the confirmation closes, whichever way it closes;
   * `null` only when the activation did not come from a DOM event. */
  trigger: HTMLElement | null;
}

/** The single action handler both surfaces dispatch to. */
export type ObsoleteToggleHandler = (request: ObsoleteToggleRequest) => void;

/** The confirmation step's copy: what `ObsoleteToggleDialog` renders. */
export interface ObsoleteToggleConfirmation {
  title: string;
  /** Names the breakpoint and the state the action moves it to. */
  body: string;
  confirmLabel: string;
  cancelLabel: string;
  /** Cancel is the default-focused button. */
  defaultFocus: "cancel";
}

/**
 * @implements CON-005 — the mandatory confirmation step's copy, resolved
 * from the breakpoint's CURRENT `lifecycle_state` so it always names the
 * state the action is actually about to write, whichever direction that is.
 */
export function obsoleteToggleConfirmation(breakpoint: BreakpointSummary): ObsoleteToggleConfirmation {
  const actionLabel = lifecycleToggleLabel(breakpoint.lifecycleState);
  const target = toggledLifecycleState(breakpoint.lifecycleState);
  const body =
    target === "obsolete"
      ? `“${breakpoint.title}” will be marked obsolete. It stays on the board — reachable via the ` +
        `“Show obsolete” filter and its deep link — with its captures, dialogue and binding decisions ` +
        `unchanged, and Restore brings it back.`
      : `“${breakpoint.title}” will be restored to active and reappear in the default board view. ` +
        `Nothing about it changes but its lifecycle state.`;
  return {
    title: `${actionLabel} breakpoint?`,
    body,
    confirmLabel: actionLabel,
    cancelLabel: CANCEL_LABEL,
    defaultFocus: "cancel",
  };
}

/** The action is reversible: `active` ⇄ `obsolete`, nothing else. The value
 * itself is CON-015's to decide, so it is resolved there rather than toggled
 * a second time here. */
export function toggledLifecycleState(state: BreakpointLifecycleState): BreakpointLifecycleState {
  return resolveObsoleteToggleTarget(state);
}

/** The request a single activation produces, built the same way from either
 * surface so the handler cannot tell them apart beyond `surface` itself. */
export function obsoleteToggleRequest(
  breakpoint: BreakpointSummary,
  surface: ObsoleteToggleSurface,
  trigger: HTMLElement | null,
): ObsoleteToggleRequest {
  return {
    breakpointId: breakpoint.id,
    currentState: breakpoint.lifecycleState,
    targetState: toggledLifecycleState(breakpoint.lifecycleState),
    surface,
    trigger,
  };
}
