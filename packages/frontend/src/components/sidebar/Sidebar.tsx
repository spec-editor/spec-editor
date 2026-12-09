"use client";

/**
 * Sidebar — the left panel of the main page.
 *
 * @implements WID-014 — the element tree is the permanent content of this
 * panel: it is visible for every view (design or run, any media axis, any
 * section a view happens to belong to), gives the right-hand view its
 * context, and never gets swapped out for a per-section sidebar. There is
 * no more per-section `sidebar` component branching here — a selected view
 * only changes what renders to the right of this panel, never what renders
 * inside it.
 */
import { ElementTree } from "@/components/ElementTree";

export interface SidebarProps {
  selectedElementId: string | null;
  onSelectReqsElement: (id: string) => void;
  focusAspect: string | null;
  /** Methodology aspect order (owner decision #2), threaded straight
   * through to `ElementTree`'s own `aspectOrder` prop. */
  aspectOrder: string[];
  /** Selecting an aspect's tree header (owner decision #1), threaded
   * straight through to `ElementTree`'s own `onSelectAspect` prop. */
  onSelectAspect: (aspect: string) => void;
  /** SCR-008 AC-3: threaded straight through to `ElementTree`'s own
   * `filterRequest` prop — the Orphans/Coverage metric cards' one-shot
   * navigation into this tree's filters. */
  filterRequest?: { unlinkedOnly: boolean; onlyThisAspect: boolean } | null;
  /** WID-062: threaded straight through to `ElementTree`'s own
   * `onOpenLineage` prop — the tree's per-row lineage action. */
  onOpenLineage?: (id: string) => void;

  className?: string;
}

export function Sidebar({
  selectedElementId,
  onSelectReqsElement,
  focusAspect,
  aspectOrder,
  onSelectAspect,
  filterRequest,
  onOpenLineage,
  className,
}: SidebarProps) {
  return (
    <div className={`sidebar ${className || ""}`} data-testid="sidebar">
      <div className="sidebar-content">
        <ElementTree
          onSelectElement={onSelectReqsElement}
          selectedId={selectedElementId || undefined}
          focusAspect={focusAspect}
          aspectOrder={aspectOrder}
          onSelectAspect={onSelectAspect}
          filterRequest={filterRequest}
          onOpenLineage={onOpenLineage}
        />
      </div>
    </div>
  );
}
