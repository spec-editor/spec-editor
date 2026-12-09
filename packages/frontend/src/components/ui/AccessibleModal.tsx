"use client";

import { useEffect, useRef, type ReactNode } from "react";

/** Shared modal shell for dialogs that reuse the edit-modal visual treatment. */
export function AccessibleModal({
  labelledBy,
  onDismiss,
  children,
}: {
  labelledBy: string;
  onDismiss: () => void;
  children: ReactNode;
}) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const onDismissRef = useRef(onDismiss);
  onDismissRef.current = onDismiss;

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previouslyFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const background = new Map<HTMLElement, string | null>();
    for (const child of Array.from(document.body.children)) {
      if (child instanceof HTMLElement && !child.contains(dialog)) {
        background.set(child, child.getAttribute("aria-hidden"));
        child.setAttribute("aria-hidden", "true");
        child.inert = true;
      }
    }
    const focusables = () => Array.from(dialog.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )).filter((el) => el.getAttribute("aria-hidden") !== "true");
    (focusables()[0] ?? dialog).focus();

    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onDismissRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusables();
      if (!items.length) { event.preventDefault(); dialog.focus(); return; }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
        event.preventDefault(); first.focus();
      }
    };
    const onFocusIn = (event: FocusEvent) => {
      if (dialog.contains(event.target as Node)) return;
      (focusables()[0] ?? dialog).focus();
    };
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("focusin", onFocusIn, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown, true);
      document.removeEventListener("focusin", onFocusIn, true);
      for (const [element, oldValue] of background) {
        if (!element.isConnected) continue;
        element.inert = false;
        if (oldValue === null) element.removeAttribute("aria-hidden");
        else element.setAttribute("aria-hidden", oldValue);
      }
      if (previouslyFocused?.isConnected) previouslyFocused.focus();
    };
  }, []);

  return <div className="edit-modal-overlay" role="presentation" onClick={onDismiss}>
    <div ref={dialogRef} className="edit-modal" role="dialog" aria-modal="true" aria-labelledby={labelledBy}
      tabIndex={-1} onClick={(event) => event.stopPropagation()}>
      {children}
    </div>
  </div>;
}
