"use client";

/**
 * shell/breakpointPostActionFocus.ts — what the Breakpoints Column does with
 * FOCUS once one of its lifecycle actions has COMPLETED, shared by both
 * action paths: the reversible "Mark obsolete"/"Restore" (CON-005) and the
 * destructive "Remove" (CON-006).
 *
 * Neither path can honour the clause itself: by the time it falls due the
 * control that was activated is usually gone. A removal detaches the card,
 * and "Mark obsolete" takes it out of the list too whenever the column's
 * "Show obsolete" filter is off (WID-019) — either way the menu entry, and
 * the kebab that owns it, have unmounted and focus would be left on
 * `<body>`. So the column places it on their behalf, from one helper, which
 * is why a removal and a toggle cannot end up handing focus on differently.
 *
 * It is a TWO-PHASE contract, because the answer depends on the list as it
 * was AND as it is:
 *
 *   1. `planBreakpointFocusHandoff()` — called with the ids the column was
 *      listing when the action completed, i.e. BEFORE the write is applied
 *      to the board's state. That is the last moment the acting card's place
 *      in the column can be read.
 *   2. `applyBreakpointFocusHandoff()` — called AFTER the column has
 *      re-rendered without it. The card now at the vacated position takes
 *      focus; when the column has no cards left, its header does.
 *
 * `useBreakpointPostActionFocus()` is the two phases wired together for a
 * React column: one `actionCompleted(id, action)` call per completed action,
 * from either path, plus the `completedAction` signal the card menu closes
 * itself on (`BreakpointCardMenu`'s `completedAction` prop).
 *
 * Nothing here writes, reads storage or knows which action ran: a completed
 * removal and a completed toggle are the same event as far as focus is
 * concerned, which is exactly why the clause is stated once.
 *
 * @implements CON-002 — "After any completed action the menu closes and focus
 * moves to the trigger of the next remaining card, or to the column header
 * when no card remains": the menu closing is the `completedAction` signal
 * this module hands the card menu, and the focus move is
 * `plan…`/`apply…`, shared by the reversible and the destructive path.
 * @implements CON-003 — the inspector's mirror of the same actions: a
 * completed action whose control went with the card hands focus back to the
 * Breakpoints Column through this very helper, so "focus returns to the
 * column" means the same node it does for the card menu.
 */

import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import type { BreakpointActionId } from "./breakpointRemoval";

/** CON-002's "Breakpoint actions" trigger — the kebab, one per card. It
 * carries `data-breakpoint-id` so the column can find a particular card's
 * trigger, and so the triggers can be read back in column order. */
export const CARD_MENU_TRIGGER_CLASS = "bp-card-menu-trigger";
/** The column header — the fallback when no card remains. */
export const COLUMN_HEADER_CLASS = "pipeline-column-header";
export const BREAKPOINT_ID_ATTR = "data-breakpoint-id";

const TRIGGER_SELECTOR = `.${CARD_MENU_TRIGGER_CLASS}[${BREAKPOINT_ID_ATTR}]`;

/** Where the acting card was in its column, taken while it was still
 * listed. `index` is `-1` when it was not listed at all — an obsolete
 * breakpoint acted on while "Show obsolete" is off, or an action taken from
 * the inspector on a card the filter hides: there is then no position to
 * inherit, but focus still has to land somewhere in the column. */
export interface BreakpointFocusHandoffPlan {
  breakpointId: string;
  index: number;
}

/** The node that takes focus once the column has re-rendered. */
export type BreakpointFocusTarget =
  | { kind: "card"; breakpointId: string }
  | { kind: "column-header" };

/** Phase 1 — call BEFORE the completed write is applied to the column's
 * state, with the ids the column is listing right now, in column order. */
export function planBreakpointFocusHandoff(
  breakpointId: string,
  listedIds: readonly string[],
): BreakpointFocusHandoffPlan {
  return { breakpointId, index: listedIds.indexOf(breakpointId) };
}

/**
 * Phase 2, decided — where focus goes, given the ids the column lists NOW.
 *
 *   - nothing left in the column → its header (CON-002's own fallback);
 *   - the acting card survived the action (a "Restore" with "Show obsolete"
 *     on, say) → its own trigger, which is the card now at that position and
 *     the one the owner was just acting on;
 *   - otherwise → the card that took its place, i.e. the one now at the
 *     vacated index, falling back to the last card when the acting one was
 *     the final card in the column;
 *   - the acting card was not listed to begin with (`index < 0`) → the first
 *     remaining card, there being no position to inherit. Focus lands in the
 *     Breakpoints Column, which is all CON-003 asks of that case.
 */
export function resolveBreakpointFocusTarget(
  plan: BreakpointFocusHandoffPlan,
  remainingIds: readonly string[],
): BreakpointFocusTarget {
  if (remainingIds.length === 0) return { kind: "column-header" };
  if (remainingIds.includes(plan.breakpointId)) return { kind: "card", breakpointId: plan.breakpointId };
  const at = plan.index < 0 ? 0 : Math.min(plan.index, remainingIds.length - 1);
  return { kind: "card", breakpointId: remainingIds[at] };
}

function scopeOf(column?: ParentNode | null): ParentNode | null {
  if (column) return column;
  return typeof document === "undefined" ? null : document;
}

/** The breakpoints the column is listing, in column order, read off the
 * cards' own triggers — so a caller that has no list of its own (a plugin
 * board, a test harness) can still resolve a target. */
export function listedBreakpointIds(column?: ParentNode | null): string[] {
  const scope = scopeOf(column);
  if (!scope) return [];
  return [...scope.querySelectorAll<HTMLElement>(TRIGGER_SELECTOR)]
    .map((trigger) => trigger.getAttribute(BREAKPOINT_ID_ATTR) ?? "")
    .filter(Boolean);
}

/** Put focus on `target`. Returns the node that took it, or `null` when the
 * column no longer has one to give (nothing is focused then, rather than
 * something arbitrary). */
export function focusBreakpointTarget(
  target: BreakpointFocusTarget,
  column?: ParentNode | null,
): HTMLElement | null {
  const scope = scopeOf(column);
  if (!scope) return null;
  if (target.kind === "card") {
    const trigger = scope.querySelector<HTMLElement>(
      `.${CARD_MENU_TRIGGER_CLASS}[${BREAKPOINT_ID_ATTR}="${escapeId(target.breakpointId)}"]`,
    );
    if (!trigger) return null;
    trigger.focus();
    return trigger;
  }
  const header = scope.querySelector<HTMLElement>(`.${COLUMN_HEADER_CLASS}`);
  if (!header) return null;
  // The header is not an interactive control, so it is only focusable at
  // all if it is taken out of the tab order first: `tabindex="-1"` makes it
  // a focus target here without adding a Tab stop for everyone else.
  if (!header.hasAttribute("tabindex")) header.setAttribute("tabindex", "-1");
  header.focus();
  return header;
}

/** `CSS.escape` where the host has it (jsdom and every browser do), falling
 * back to the plain id — breakpoint ids are `BP-<n>`, which needs no
 * escaping, and a broken selector must not take the removal down with it. */
function escapeId(value: string): string {
  return typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(value) : value;
}

/** Phase 2 — call AFTER the column has re-rendered without the acting card.
 * Returns the node that took focus. */
export function applyBreakpointFocusHandoff(
  plan: BreakpointFocusHandoffPlan | null,
  column?: ParentNode | null,
): HTMLElement | null {
  if (!plan) return null;
  const scope = scopeOf(column);
  if (!scope) return null;
  return focusBreakpointTarget(resolveBreakpointFocusTarget(plan, listedBreakpointIds(scope)), scope);
}

/** A completed action, as the card menu hears about it: the breakpoint it
 * was taken on and which of the two it was. A fresh object per completion —
 * the card menu closes on the CHANGE, so two runs of the same action on the
 * same breakpoint are two signals. */
export interface BreakpointActionCompletion {
  breakpointId: string;
  action: BreakpointActionId;
}

export interface BreakpointPostActionFocus {
  /** Hand this to every card menu in the column: the one whose breakpoint it
   * names closes itself (CON-002's "the menu closes"). */
  completedAction: BreakpointActionCompletion | null;
  /** Call once an action has completed — the write landed and the column's
   * own state is about to be updated with it. Both paths call this and
   * nothing else. */
  actionCompleted: (breakpointId: string, action: BreakpointActionId) => void;
}

/**
 * The two phases, wired for a React column: `listedIds` is what the column
 * renders (in order) and `column` the element the cards live in.
 *
 * The plan is taken synchronously, inside `actionCompleted`, off the listing
 * of the render the action was completed in — before the state update that
 * drops the card has been applied. It is placed from an effect keyed on that
 * listing, i.e. on the commit that dropped it, when the card that inherits
 * focus is the one actually on screen.
 */
export function useBreakpointPostActionFocus(
  listedIds: readonly string[],
  column: RefObject<HTMLElement | null>,
): BreakpointPostActionFocus {
  const [completedAction, setCompletedAction] = useState<BreakpointActionCompletion | null>(null);
  const pending = useRef<BreakpointFocusHandoffPlan | null>(null);
  const listed = useRef(listedIds);
  listed.current = listedIds;

  const actionCompleted = useCallback((breakpointId: string, action: BreakpointActionId) => {
    pending.current = planBreakpointFocusHandoff(breakpointId, listed.current);
    setCompletedAction({ breakpointId, action });
  }, []);

  const listedKey = listedIds.join(" ");
  useEffect(() => {
    const plan = pending.current;
    if (!plan) return;
    pending.current = null;
    applyBreakpointFocusHandoff(plan, column.current);
  }, [listedKey, completedAction, column]);

  return { completedAction, actionCompleted };
}
