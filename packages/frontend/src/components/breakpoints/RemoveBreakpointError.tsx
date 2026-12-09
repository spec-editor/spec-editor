"use client";

/**
 * RemoveBreakpointError — the non-blocking error the breakpoint "Remove"
 * action leaves on screen when persisting a confirmed removal fails, from
 * either entry point (CON-002/CON-003) alike. State comes from
 * `shell/breakpointRemoval.ts`'s `createRemoveFlow`: this component only
 * reads `RemoveFlowState.failed` and calls `retry()`/`dismissError()` — it
 * decides nothing about the write itself.
 *
 * @implements CON-012 — the failure handling's UI half: a dismissible,
 * non-blocking message naming the breakpoint and stating the removal
 * failed, with a "Retry" affordance that calls `retry()` — the exact same
 * `persistRemoval` write, with no confirmation dialog reopened — and, on
 * success, the removal outcome (CON-011) `onRemoved` applies the same way a
 * confirmed removal would have. Dismissing calls `dismissError()`, which
 * issues no further write and leaves the breakpoint in its pre-removal
 * state.
 */
import type { BreakpointSummary, RemoveFailure } from "@/shell/breakpointRemoval";

export interface RemoveBreakpointErrorProps {
  breakpoint: BreakpointSummary;
  failure: RemoveFailure;
  /** A retry write is in flight — both actions are disabled so a second
   * activation cannot stack on top of it. */
  busy?: boolean;
  onRetry: () => void;
  onDismiss: () => void;
}

export function RemoveBreakpointError({
  breakpoint,
  failure,
  busy = false,
  onRetry,
  onDismiss,
}: RemoveBreakpointErrorProps) {
  return (
    <div className="bp-remove-failure" data-spec-id="CON-012" role="status" data-testid="bp-remove-error">
      <span className="bp-remove-failure-message" data-testid="bp-remove-error-message">
        Could not remove “{breakpoint.title}”: {failure.error.message}
      </span>
      <div className="bp-remove-failure-actions">
        <button
          type="button"
          className="toolbar-btn"
          onClick={onRetry}
          disabled={busy}
          data-testid="bp-remove-error-retry"
          data-tip="Retries the same removal write. No confirmation is asked again."
        >
          {busy ? "Working…" : "Retry"}
        </button>
        <button
          type="button"
          className="bp-remove-failure-dismiss"
          onClick={onDismiss}
          disabled={busy}
          aria-label="Dismiss"
          data-testid="bp-remove-error-dismiss"
          data-tip="Leaves the breakpoint on the board, unchanged."
        >
          ×
        </button>
      </div>
    </div>
  );
}
