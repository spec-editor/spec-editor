import { forwardRef } from "react";
import { uiText } from "@/config/uiPresentation";

/**
 * @implements COM-2082 — the narrow-layout navigation toggle: a compact icon
 * button in the standard icon-button style (`toolbar-btn`) that sits in the
 * toolbar row. Its accessible name and tooltip are the catalog's
 * `navOpen` / `navClose` texts, never literals in the page.
 */
export const SidebarDrawerToggle = forwardRef<
  HTMLButtonElement,
  { open: boolean; onToggle: () => void }
>(function SidebarDrawerToggle({ open, onToggle }, ref) {
  const label = uiText(open ? "navClose" : "navOpen");
  return (
    <button
      ref={ref}
      type="button"
      className="toolbar-btn sidebar-drawer-toggle"
      data-spec-id="CON-179"
      aria-label={label}
      aria-expanded={open}
      aria-controls="element-navigation"
      data-tip={label}
      title={label}
      onClick={onToggle}
    >
      {open ? "✕" : "☰"}
    </button>
  );
});
