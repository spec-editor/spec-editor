/**
 * shell/breakpointObsoleteToggleOutcome.ts — what a confirmed "Mark obsolete /
 * Restore" (CON-005) resolves to: the one value the toggle would write.
 *
 * @implements CON-015 — the resolver for the SINGLE field a confirmed toggle
 * writes: the toggled value of `lifecycle_state` (FIE-022), `active` →
 * `obsolete` for "Mark obsolete" and `obsolete` → `active` for "Restore". It
 * is pure — it reads the record's current state and returns the target,
 * writing nothing and naming no other field, which is what keeps the captured
 * context, transcript, binding decisions and occurrence history out of the
 * change. `removed` is terminal (FIE-022), so a toggle asked for out of it is
 * refused here rather than reaching a write.
 *
 * The visible half of CON-015 — the card re-rendering in place with the new
 * badge, the muted styling, filter membership and the active-only counts —
 * follows from that value; this module only decides it.
 */

import {
  ACTIVE_LIFECYCLE_STATE,
  OBSOLETE_LIFECYCLE_STATE,
  REMOVED_LIFECYCLE_STATE,
  isTerminalLifecycleState,
  validateTransition,
  type BoardLifecycleState,
  type BreakpointRecordLifecycleState,
} from "./breakpointLifecycleState";

/**
 * The value a confirmed toggle writes onto the breakpoint whose
 * `lifecycle_state` is `current`: the other board state.
 *
 * Throws when `current` is `removed` — the terminal value has no toggle
 * target, so the refusal happens before anything is asked to persist. The
 * transition table (`ALLOWED_TRANSITIONS`) is still the authority on what is
 * legal, so this cannot drift away from FIE-022.
 */
export function resolveObsoleteToggleTarget(
  current: BreakpointRecordLifecycleState,
): BoardLifecycleState {
  if (isTerminalLifecycleState(current)) {
    throw new Error(
      `"${REMOVED_LIFECYCLE_STATE}" is terminal: no obsolete-toggle target exists for it`,
    );
  }
  const target =
    current === ACTIVE_LIFECYCLE_STATE ? OBSOLETE_LIFECYCLE_STATE : ACTIVE_LIFECYCLE_STATE;
  validateTransition(current, target);
  return target;
}
