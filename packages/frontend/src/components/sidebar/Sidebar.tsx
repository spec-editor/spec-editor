"use client";

/**
 * Sidebar — the left panel's content for the active VIEW (task 9.1,
 * reworked by the 2026-09-20 UX audit fix, then again by phase 11.3a's
 * modular shell). The Spec section's tree (`ElementTree`) is wired
 * directly here — it's the shell's own, not a registry entry — every
 * other section's sidebar content comes from that section's ACTIVE view's
 * registered `sidebar` component (`shell/types.ts`'s `SectionView.sidebar`
 * — e.g. Pro's `AgentsTree`/`OpsTree`, via `useFindView`, so it updates
 * the moment a Pro bundle finishes loading, no reload needed). A section
 * with no `sidebar` on its active view (or not yet loaded) simply shows
 * no left-panel content, same as before a Pro bundle exists at all.
 *
 * The audit's own tab strip (`.sidebar-tabs`, `WID-013`) stays gone —
 * picking a section is done once, in the app bar's `SectionTabs`
 * (`ViewSwitcher.tsx`), not duplicated here (Nielsen H4). This component
 * just shows which section is active, as a small static caption (that
 * section's own `caption` field), and renders that section's content.
 */
import { ElementTree } from "@/components/ElementTree";
import { useFindView } from "@/shell/registry";
import type { ViewMode } from "@/components/ViewSwitcher";

export interface SidebarProps {
  /** The currently active view (not just its section) — resolving the
   * per-view `sidebar` component needs the specific view, not only which
   * section it belongs to. */
  viewMode: ViewMode;

  // Spec section (ElementTree)
  selectedElementId: string | null;
  onSelectReqsElement: (id: string) => void;
  focusAspect: string | null;
  /** Methodology aspect order (owner decision #2), threaded straight
   * through to `ElementTree`'s own `aspectOrder` prop. */
  aspectOrder: string[];
  /** Selecting an aspect's tree header (owner decision #1), threaded
   * straight through to `ElementTree`'s own `onSelectAspect` prop. */
  onSelectAspect: (aspect: string) => void;

  // Every other section's own `sidebar` component
  onNavigate: (id: string, viewId: ViewMode) => void;

  className?: string;
}

export function Sidebar({
  viewMode,
  selectedElementId,
  onSelectReqsElement,
  focusAspect,
  aspectOrder,
  onSelectAspect,
  onNavigate,
  className,
}: SidebarProps) {
  const found = useFindView(viewMode);
  const isSpec = found?.section.id === "spec";
  const PluginSidebar = found?.view.sidebar;

  return (
    <div className={`sidebar ${className || ""}`} data-testid="sidebar">
      <div className="sidebar-caption" data-testid="sidebar-caption">
        {found?.section.caption ?? ""}
      </div>
      <div className="sidebar-content">
        {isSpec ? (
          <ElementTree
            onSelectElement={onSelectReqsElement}
            selectedId={selectedElementId || undefined}
            focusAspect={focusAspect}
            aspectOrder={aspectOrder}
            onSelectAspect={onSelectAspect}
          />
        ) : PluginSidebar ? (
          <PluginSidebar
            selectedId={selectedElementId}
            onNavigate={onNavigate}
          />
        ) : null}
      </div>
    </div>
  );
}
