"use client";

/**
 * shell/selection.ts — the app's "currently selected element" + "current
 * view" as shared, module-level state (rather than `pages/index.tsx`
 * `useState`), so a component registered generically by a plugin bundle —
 * a header action (`registerHeaderAction`), a view's own `tools`/
 * `sidebar`, a diagram overlay's `inspector` — can read/change it without
 * `pages/index.tsx` having to thread a bespoke callback prop through the
 * registry for every such component (it receives NO shell-specific props
 * at all — see `shell/types.ts`'s `HeaderActionComponent`).
 *
 * `pages/index.tsx` itself also reads this via `useSelection()` for its
 * own `selectedElementId`/`viewMode` — it's the single source of truth
 * for both, same as before phase 11.3a's `useState` calls, just lifted out
 * so anything else can share it. Everything ELSE `pages/index.tsx` derives
 * from a selection/view change (diagram aspect, sidebar tab, `showDetail`,
 * ...) is still that component's own local state, reacting to this
 * store's values via ordinary `useEffect`s exactly as it reacted to its
 * own local `useState` before.
 */
import { useCallback, useSyncExternalStore } from "react";

export interface SelectionState {
  selectedId: string | null;
  viewMode: string;
}

// SCR-019: Owner Inbox is the default route — same fallback value as
// `components/ViewSwitcher.tsx`'s `resolveStoredViewMode`/`loadViewMode`,
// which overwrite this on mount (`pages/index.tsx`'s first effect) once
// they've resolved whatever's actually persisted.
let state: SelectionState = { selectedId: null, viewMode: "inbox" };
const listeners = new Set<() => void>();

/** @implements STE-060 — question ids belong to Inbox selection, including nonnumeric ids. */
const isElementId = (id: string | null): boolean => id === null || !id.startsWith("Q-");

function setState(next: Partial<SelectionState>): void {
  state = { ...state, ...next };
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): SelectionState {
  return state;
}

/** The selected element outside React (host bridges such as `atlasHost`). */
export function getSelectedId(): string | null {
  return state.selectedId;
}

export interface UseSelectionResult extends SelectionState {
  /** Select an element (or clear the selection with `null`) without
   * changing the current view. */
  selectElement: (id: string | null) => void;
  /** Select an element AND switch to the given view id in one step — the
   * cross-view "jump" pattern (a sidebar tree entry, a header action's
   * "captured — jump to Pipeline", "⟲ Reengineer… — jump to Agents"). */
  navigateTo: (id: string, viewId: string) => void;
  /** Switch the current view without changing the selected element. */
  setViewMode: (viewId: string) => void;
}

export function useSelection(): UseSelectionResult {
  const snapshot = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

  const selectElement = useCallback((id: string | null) => { if (isElementId(id)) setState({ selectedId: id }); }, []);
  const navigateTo = useCallback((id: string, viewId: string) => setState(isElementId(id) ? { selectedId: id, viewMode: viewId } : { viewMode: viewId }), []);
  const setViewMode = useCallback((viewId: string) => setState({ viewMode: viewId }), []);

  return { ...snapshot, selectElement, navigateTo, setViewMode };
}
