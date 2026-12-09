"use client";

/**
 * ObsoleteToggleDialog — the mandatory confirmation step the breakpoint
 * "Mark obsolete"/"Restore" trigger opens before anything is written, from
 * the card menu (CON-002) and the Breakpoint Inspector (CON-003) alike.
 * Copy comes from `shell/breakpointObsoleteToggle.ts`'s
 * `obsoleteToggleConfirmation()`, so both entry points show the same words.
 *
 * @implements CON-005 — the confirmation step: it names the breakpoint and
 * the lifecycle state the action moves it to, gives Cancel the default
 * focus, cancels on Escape with no persistence call, and returns focus to
 * the invoking trigger — the element the request captured — when it closes,
 * either way. Confirming calls `onConfirm` only; wiring that to the
 * persistence write (CON-015) is the caller's job, not this component's.
 */
import { useEffect, useRef } from "react";
import { obsoleteToggleConfirmation } from "@/shell/breakpointObsoleteToggle";
import type { BreakpointSummary } from "@/shell/breakpointRemoval";

export interface ObsoleteToggleDialogProps {
  breakpoint: BreakpointSummary;
  /** The confirmed write is in flight — both buttons are disabled and
   * Escape/click-outside are suppressed so it cannot be cancelled into a
   * half-known state. */
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  /** The card menu item or inspector button that opened this dialog — the
   * trigger the request captured. Focus goes back there on close; without
   * it, whatever had focus when the dialog mounted gets it back. */
  returnFocusTo?: HTMLElement | null;
}

export function ObsoleteToggleDialog({
  breakpoint,
  busy = false,
  onConfirm,
  onCancel,
  returnFocusTo,
}: ObsoleteToggleDialogProps) {
  const copy = obsoleteToggleConfirmation(breakpoint);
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
      data-spec-id="CON-005"
      role="presentation"
      onClick={() => !busy && onCancel()}
    >
      <div
        className="edit-confirm-dialog bp-confirm-dialog"
        onClick={(e) => e.stopPropagation()}
        role="alertdialog"
        aria-modal="true"
        aria-label={copy.title}
        data-testid="bp-obsolete-toggle-dialog"
      >
        <div className="edit-confirm-title">{copy.title}</div>
        <div className="bp-confirm-body" data-testid="bp-obsolete-toggle-body">
          {copy.body}
        </div>
        <div className="bp-confirm-actions">
          <button
            type="button"
            className="toolbar-btn"
            onClick={onCancel}
            disabled={busy}
            autoFocus
            data-testid="bp-obsolete-toggle-cancel"
            data-tip="Close this dialog and leave the breakpoint's lifecycle state unchanged."
          >
            {copy.cancelLabel}
          </button>
          <button
            type="button"
            className="toolbar-btn"
            onClick={onConfirm}
            disabled={busy}
            data-testid="bp-obsolete-toggle-confirm"
            data-tip="Writes the toggled lifecycle_state. Nothing is deleted, and it can be undone."
          >
            {busy ? "Working…" : copy.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
