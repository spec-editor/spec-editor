"use client";

/**
 * RemoveBreakpointDialog — the confirmation the breakpoint "Remove" action
 * always opens, from the card menu (CON-002) and from the Breakpoint
 * Inspector (CON-003) alike. Copy comes from
 * `shell/breakpointRemoval.ts`'s `removeConfirmation()`, so both entry
 * points show the same words.
 *
 * @implements CON-006 — the mandatory confirmation step: it names the
 * breakpoint, states the action cannot be undone, gives Cancel the default
 * focus, cancels on Escape, and returns focus to the trigger that opened
 * it when it closes (either way it closes).
 */
import { useEffect, useRef } from "react";
import { removeConfirmation, type BreakpointSummary } from "@/shell/breakpointRemoval";

export interface RemoveBreakpointDialogProps {
  breakpoint: BreakpointSummary;
  /** The confirmed write is in flight — both buttons are disabled and
   * Escape/click-outside are suppressed so it cannot be cancelled into a
   * half-known state. */
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  /** The card menu item or inspector button that opened this dialog.
   * Focus goes back there on close; without it, whatever had focus when
   * the dialog mounted gets it back. */
  returnFocusTo?: HTMLElement | null;
}

export function RemoveBreakpointDialog({
  breakpoint,
  busy = false,
  onConfirm,
  onCancel,
  returnFocusTo,
}: RemoveBreakpointDialogProps) {
  const copy = removeConfirmation(breakpoint);
  // Read once, at mount: by the time the dialog closes the trigger may
  // have re-rendered, but the element itself is the same node.
  const trigger = useRef<HTMLElement | null>(null);
  if (trigger.current === null) {
    trigger.current =
      returnFocusTo ?? (typeof document === "undefined" ? null : (document.activeElement as HTMLElement | null));
  }

  useEffect(() => {
    const restoreTo = trigger.current;
    return () => restoreTo?.focus?.();
  }, []);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (busy) return;
      if (e.key === "Escape") onCancel();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [busy, onCancel]);

  return (
    <div
      className="edit-confirm-overlay"
      data-spec-id="CON-006"
      role="presentation"
      onClick={() => !busy && onCancel()}
    >
      <div
        className="edit-confirm-dialog bp-confirm-dialog"
        onClick={(e) => e.stopPropagation()}
        role="alertdialog"
        aria-modal="true"
        aria-label={copy.title}
        data-testid="bp-remove-dialog"
      >
        <div className="edit-confirm-title">{copy.title}</div>
        <div className="bp-confirm-body" data-testid="bp-remove-body">
          {copy.body}
        </div>
        <div className="bp-confirm-actions">
          <button
            type="button"
            className="toolbar-btn"
            onClick={onCancel}
            disabled={busy}
            autoFocus
            data-testid="bp-remove-cancel"
            data-tip="Close this dialog and leave the breakpoint on the board."
          >
            {copy.cancelLabel}
          </button>
          <button
            type="button"
            className="toolbar-btn toolbar-btn-danger"
            onClick={onConfirm}
            disabled={busy}
            data-testid="bp-remove-confirm"
            data-tip="Detaches this breakpoint from the board. This cannot be undone."
          >
            {busy ? "Working…" : copy.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
