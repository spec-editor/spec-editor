/**
 * shell/breakpointRemoval.ts — the shell-owned contract behind the
 * breakpoint "Remove" action, shared by both of its entry points: the
 * breakpoint card's lifecycle menu (CON-002) and the Breakpoint
 * Inspector's secondary actions (CON-003). One module decides where the
 * entry sits, how it is labelled and styled, what the confirmation says,
 * and what a single activation is allowed to do — so the two entry points
 * cannot drift apart.
 *
 * @implements CON-006 — placement (LAST entry, separated by a divider from
 * the reversible "Mark obsolete"/"Restore" entry), labelling ("Remove",
 * destructive styling), availability in either lifecycle state, and the
 * mandatory confirmation: `requestRemoval()` only opens the dialog, and
 * nothing is ever written before `confirm()`.
 *
 * What a CONFIRMED removal does is deliberately not decided here: exactly
 * one of the caller's `onRemoved` (the removal outcome, CON-011) and
 * `onRemovalFailed` (the failure handling, CON-012) callbacks runs per
 * confirmation, so neither path is left undefined.
 *
 * @implements CON-012 — the failure side's write path: a failed write's
 * request is retained in `RemoveFlowState.failed` (not just handed to
 * `onRemovalFailed` and forgotten), so `retry()` can re-invoke
 * `persistRemoval` for that SAME request directly — no confirmation
 * reopened — and `dismissError()` can drop it without ever writing. Both
 * `confirm()` and `retry()` run through the one `runPersist()` write, so a
 * retried removal resolves into `onRemoved`/`onRemovalFailed` exactly the
 * same way the original confirmation would have. The non-blocking message
 * itself is `components/breakpoints/RemoveBreakpointError.tsx`, which reads
 * `failed` and calls `retry()`/`dismissError()` — nothing here renders it.
 */

import {
  REMOVED_LIFECYCLE_STATE,
  type BoardLifecycleState,
  type BreakpointRecordLifecycleState,
} from "./breakpointLifecycleState";

/** The two states a breakpoint can be in ON THE BOARD, and the only two the
 * lifecycle entry toggles between — FIE-022's enum minus its terminal
 * value, which no lifecycle entry ever targets and which has no card to
 * render an entry on (what a removed record has instead is the inspector's
 * read-only state, `shell/breakpointRemovedState.ts`). The field itself —
 * its values, its transition table and its write — is
 * `shell/breakpointLifecycleState.ts`. */
export type BreakpointLifecycleState = BoardLifecycleState;

export { REMOVED_LIFECYCLE_STATE, type BreakpointRecordLifecycleState };

/** The little a lifecycle action needs to know about its breakpoint: the
 * id it writes against and the name the confirmation dialog shows. */
export interface BreakpointSummary {
  id: string;
  title: string;
  lifecycleState: BreakpointLifecycleState;
}

export type BreakpointActionId = "lifecycle-toggle" | "remove";

export interface BreakpointAction {
  id: BreakpointActionId;
  label: string;
  /** Ready-to-render class list for this entry point's element. */
  className: string;
  /** Destructive entry — rendered in the danger colour. */
  danger: boolean;
  /** A divider is rendered above this entry. */
  separatorAbove: boolean;
  /** Activating it opens the confirmation dialog rather than writing. */
  confirms: boolean;
}

/** Class names are the ones `styles/globals.css` already defines for the
 * Pipeline board, so the entry looks the same wherever it is rendered. */
export const MENU_ITEM_CLASS = "bp-card-menu-item";
export const MENU_ITEM_DANGER_CLASS = "bp-card-menu-item--danger";
export const MENU_SEPARATOR_CLASS = "bp-card-menu-separator";
export const INSPECTOR_ACTION_CLASS = "toolbar-btn";
export const INSPECTOR_ACTION_DANGER_CLASS = "toolbar-btn-danger";

export const REMOVE_LABEL = "Remove";
export const CANCEL_LABEL = "Cancel";

/**
 * @implements CON-005 — the label resolver: "Mark obsolete" while the
 * breakpoint is `active`, "Restore" once it is `obsolete`. It takes the state
 * as an argument and holds none of its own, so every surface that renders the
 * entry (the card menu's first item, the inspector's secondary action) flips
 * its label with `lifecycle_state` by construction. It lives beside the
 * removal entry so the ordering contract ("Remove is the entry AFTER it") can
 * be stated in one place; what activating it does is CON-005's own module,
 * `shell/breakpointObsoleteToggle.ts`.
 */
export function lifecycleToggleLabel(state: BreakpointLifecycleState): string {
  return state === "active" ? "Mark obsolete" : "Restore";
}

function actions(itemClass: string, dangerClass: string, breakpoint: BreakpointSummary): BreakpointAction[] {
  return [
    {
      id: "lifecycle-toggle",
      label: lifecycleToggleLabel(breakpoint.lifecycleState),
      className: itemClass,
      danger: false,
      separatorAbove: false,
      confirms: true,
    },
    {
      id: "remove",
      label: REMOVE_LABEL,
      className: `${itemClass} ${dangerClass}`,
      danger: true,
      separatorAbove: true,
      confirms: true,
    },
  ];
}

/** CON-002's entries, in menu order: the reversible lifecycle entry, then
 * "Remove" last, behind a separator. Both lifecycle states get both. */
export function breakpointCardMenuActions(breakpoint: BreakpointSummary): BreakpointAction[] {
  return actions(MENU_ITEM_CLASS, MENU_ITEM_DANGER_CLASS, breakpoint);
}

/** CON-003's secondary actions, in the same order and with the same
 * labels — the inspector offers Remove for either lifecycle state too. */
export function breakpointInspectorActions(breakpoint: BreakpointSummary): BreakpointAction[] {
  return actions(INSPECTOR_ACTION_CLASS, INSPECTOR_ACTION_DANGER_CLASS, breakpoint);
}

export interface RemoveConfirmation {
  title: string;
  /** Names the breakpoint, says the action cannot be undone, and says the
   * board offers nothing that puts it back (CON-011's no-undo clause: "the
   * confirmation text says so"). */
  body: string;
  confirmLabel: string;
  cancelLabel: string;
  danger: true;
  /** Cancel is the default-focused button. */
  defaultFocus: "cancel";
}

export function removeConfirmation(breakpoint: BreakpointSummary): RemoveConfirmation {
  return {
    title: "Remove breakpoint?",
    body:
      `“${breakpoint.title}” will be detached from the Pipeline board together with ` +
      `its captures, dialogue and binding decisions. This cannot be undone: the board ` +
      `offers no way to restore a removed breakpoint.`,
    confirmLabel: REMOVE_LABEL,
    cancelLabel: CANCEL_LABEL,
    danger: true,
    defaultFocus: "cancel",
  };
}

/** Which of the two entry points opened the action — the one focus goes
 * back to when the dialog closes, whichever way it closes. */
export type RemoveTriggerKind = "card-menu" | "inspector";

export interface RemoveRequest {
  breakpoint: BreakpointSummary;
  trigger: RemoveTriggerKind;
}

export interface RemoveFlowHandlers {
  /** The single `lifecycle_state = removed` write (CON-012's contract).
   * Rejecting — or throwing — routes to `onRemovalFailed`. */
  persistRemoval: (breakpoint: BreakpointSummary) => void | Promise<void>;
  /** CON-011: the removal outcome, applied once the write succeeded. */
  onRemoved: (request: RemoveRequest) => void;
  /** CON-012: the failure handling, given the same request plus the error. */
  onRemovalFailed: (request: RemoveRequest, error: Error) => void;
}

/**
 * @implements CON-012 — the last failed write, retained so `retry()` can
 * re-run exactly it without a caller having to thread the request back in,
 * and the error the non-blocking UI (`RemoveBreakpointError`) names.
 */
export interface RemoveFailure {
  request: RemoveRequest;
  error: Error;
}

export interface RemoveFlowState {
  /** The confirmation currently on screen, or `null` when there is none. */
  pending: RemoveRequest | null;
  /** A confirmed write — the initial one or a retry — is in flight. */
  busy: boolean;
  /** CON-012: the write `retry()` re-runs, or `null` once it has succeeded,
   * been retried successfully, been dismissed, or a fresh confirmation was
   * opened (`requestRemoval` clears a stale failure the same way). */
  failed: RemoveFailure | null;
}

export interface RemoveFlow {
  getState: () => RemoveFlowState;
  subscribe: (listener: () => void) => () => void;
  /** A single activation: opens the confirmation, writes nothing. */
  requestRemoval: (breakpoint: BreakpointSummary, trigger: RemoveTriggerKind) => void;
  /** Cancel/Escape: closes the confirmation, writes nothing. */
  cancel: () => void;
  /** The only path that writes from a confirmation. Resolves once exactly
   * one of `onRemoved`/`onRemovalFailed` has run. */
  confirm: () => Promise<void>;
  /**
   * @implements CON-012 — Retry: re-invokes `persistRemoval` for the last
   * failed request directly, without reopening the confirmation dialog.
   * A no-op when there is nothing failed to retry, or a write is already
   * in flight. Resolves once exactly one of `onRemoved`/`onRemovalFailed`
   * has run again; success applies the removal outcome (CON-011) the same
   * way the original confirmation would have.
   */
  retry: () => Promise<void>;
  /**
   * @implements CON-012 — dismissing the error: clears it without issuing
   * any write, leaving the breakpoint in its pre-removal state.
   */
  dismissError: () => void;
}

const IDLE: RemoveFlowState = { pending: null, busy: false, failed: null };

export function createRemoveFlow(handlers: RemoveFlowHandlers): RemoveFlow {
  let state: RemoveFlowState = IDLE;
  const listeners = new Set<() => void>();

  function setState(next: RemoveFlowState) {
    state = next;
    for (const listener of [...listeners]) listener();
  }

  /** The single write both `confirm()` and `retry()` run: same handlers,
   * same success/failure branching, so a retried write cannot behave
   * differently from the write it is retrying. `pendingDuringWrite` is the
   * only difference — `confirm()` keeps the dialog's request visible while
   * busy, `retry()` has no dialog to keep open. */
  async function runPersist(request: RemoveRequest, pendingDuringWrite: RemoveRequest | null) {
    setState({ pending: pendingDuringWrite, busy: true, failed: null });
    try {
      await handlers.persistRemoval(request.breakpoint);
    } catch (error) {
      const err = error instanceof Error ? error : new Error(String(error));
      setState({ pending: null, busy: false, failed: { request, error: err } });
      handlers.onRemovalFailed(request, err);
      return;
    }
    setState(IDLE);
    handlers.onRemoved(request);
  }

  return {
    getState: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    requestRemoval(breakpoint, trigger) {
      // A write in flight owns the flow; re-activating a trigger must not
      // stack a second confirmation on top of it.
      if (state.busy) return;
      setState({ pending: { breakpoint, trigger }, busy: false, failed: null });
    },
    cancel() {
      if (state.busy) return;
      setState(IDLE);
    },
    async confirm() {
      const request = state.pending;
      // Nothing was confirmed, so nothing may be written: the only way to
      // reach the write is through a confirmation the user just accepted.
      if (!request || state.busy) return;
      await runPersist(request, request);
    },
    async retry() {
      const failed = state.failed;
      if (!failed || state.busy) return;
      await runPersist(failed.request, null);
    },
    dismissError() {
      if (state.busy || !state.failed) return;
      setState(IDLE);
    },
  };
}
