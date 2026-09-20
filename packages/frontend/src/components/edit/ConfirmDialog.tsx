"use client";

/**
 * ConfirmDialog — a small reusable overlay confirmation, used by
 * `ElementDetail`'s Delete flow (task 9.6) — a plain confirm, or (for
 * SRC-* protected elements) a first "this is protected, continue?" step
 * followed by a second, `danger`-styled "force delete?" step. Styled after
 * `components/diff/VersionModal.tsx`'s overlay (ESC-to-cancel, click
 * outside to cancel) but under its own `.edit-confirm-*` classes (see
 * `styles/globals.css`) rather than reusing `.diff-modal-*` — this feature
 * owns its own CSS namespace per task 9.6's contract.
 */
import { useEffect } from "react";

export interface ConfirmDialogProps {
  title: string;
  message: React.ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  /** Red confirm button + border — for an irreversible/destructive action. */
  danger?: boolean;
  /** Disables both buttons and swaps the confirm label for "Working…" while
   * an async action (the actual delete/write call) is in flight. ESC and
   * click-outside are also suppressed while busy. */
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  title,
  message,
  confirmLabel = "Confirm",
  cancelLabel = "Cancel",
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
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
      onClick={() => !busy && onCancel()}
      role="presentation"
    >
      <div
        className="edit-confirm-dialog"
        onClick={(e) => e.stopPropagation()}
        role="alertdialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="edit-confirm-title">{title}</div>
        <div className="edit-confirm-message">{message}</div>
        <div className="edit-confirm-actions">
          <button
            type="button"
            className="edit-confirm-btn"
            onClick={onCancel}
            disabled={busy}
            data-testid="edit-confirm-cancel"
            data-tip="Close this dialog without doing anything."
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`edit-confirm-btn ${danger ? "edit-confirm-btn--danger" : "edit-confirm-btn--primary"}`}
            onClick={onConfirm}
            disabled={busy}
            autoFocus
            data-testid="edit-confirm-confirm"
            data-tip={danger ? "This cannot be undone once you proceed." : "Applies the action described in this dialog."}
          >
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
