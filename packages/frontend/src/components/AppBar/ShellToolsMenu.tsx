"use client";

/**
 * @implements REQ-176
 * @implements WID-056
 *
 * The shell's secondary toolbar controls (pipeline chip, header actions, the
 * view's own tools, theme). Inline for most views; a view that hosts its own
 * controls in the toolbar row (`hostsToolbar`, Atlas) collapses them into one
 * "More controls" menu so the row stays a single row at 1440 and 1100 px.
 * The items stay mounted while the menu is closed, so their state survives.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";

export function ShellToolsMenu({ collapsed, children }: { collapsed: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const [anchor, setAnchor] = useState<{ top: number; right: number } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);

  // Keep the fixed list under the toggle when the toolbar reflows while the menu is open.
  useEffect(() => {
    if (!open || !toggle.current) return;
    const button = toggle.current;
    const place = () => {
      const r = button.getBoundingClientRect();
      const next = { top: r.bottom + 4, right: window.innerWidth - r.right };
      setAnchor((prev) => (prev && prev.top === next.top && prev.right === next.right ? prev : next));
    };
    place();
    const observer = new ResizeObserver(place);
    if (root.current?.parentElement) observer.observe(root.current.parentElement);
    window.addEventListener("resize", place);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", place);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !root.current?.contains(event.target as Node)) setOpen(false);
    };
    // @implements REQ-517 — pointerdown handles touch taps as well as mouse clicks.
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  if (!collapsed) return <>{children}</>;
  return (
    <div ref={root} className="slim-toolbar-more" data-spec-id="CON-178">
      <button
        ref={toggle}
        type="button"
        className="slim-toolbar-more-toggle"
        aria-label="More controls"
        aria-expanded={open}
        data-tip="More controls"
        onClick={(event) => {
          // The toolbar row scrolls horizontally, so the list is fixed to the viewport, not clipped by the row.
          const r = event.currentTarget.getBoundingClientRect();
          setAnchor({ top: r.bottom + 4, right: window.innerWidth - r.right });
          setOpen((value) => !value);
        }}
      >
        ⋯
      </button>
      <div className="slim-toolbar-more-list" role="group" aria-label="More controls" hidden={!open} style={anchor ?? undefined}>
        {children}
      </div>
    </div>
  );
}
