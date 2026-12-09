import type { ReactNode } from "react";

/**
 * @implements COM-2081 — page content keeps the standard side padding of the
 * web UI at every window width, including the narrow drawer layout, so no
 * heading, label, button, link or empty-state text touches the left edge.
 */
export function PageContent({ children }: { children: ReactNode }) {
  return (
    <div className="page-content">
      {children}
    </div>
  );
}
