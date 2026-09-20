/**
 * Pure data → model logic for the left sidebar (task 9.1): the sidebar tab
 * state and the tab↔view-section sync with `components/ViewSwitcher.tsx`.
 * No React, no DOM (beyond guarded `localStorage` access) — everything
 * here is unit-testable with plain `vitest run`.
 *
 * The modular shell + plugin UI package split: a "sidebar tab" and a
 * "view section" are now literally the same registry concept (both are
 * just a registered section's `id` — `shell/registry.ts`), so this module
 * no longer carries a `SidebarTab` distinct from `ViewSection`, nor the
 * `SECTION_TO_TAB`/`TAB_TO_SECTION` maps that used to translate between
 * two closed three-value unions. `AgentsTree.tsx`/`OpsTree.tsx`'s own pure
 * grouping/filtering helpers moved out with those components — they are
 * plugin-owned now.
 *
 * Owner decision (2026-09-20, #4): the tab id `"reqs"` was renamed to
 * `"spec"` — `resolveStoredSidebarTab` still maps a legacy persisted
 * `"reqs"` value to `"spec"` so an existing user's `localStorage` doesn't
 * silently fall back to the default instead.
 */
import { defaultViewForSection, sectionOfView, getRegisteredSectionIds, type ViewMode, type ViewSection } from "@/components/ViewSwitcher";

// ──────────────────────────────────────────────────────────────────────
// Sidebar tab + persistence
// ──────────────────────────────────────────────────────────────────────

export type SidebarTab = ViewSection;

export const SIDEBAR_TAB_STORAGE_KEY = "specEditor.sidebarTab";
export const SIDEBAR_VISIBLE_STORAGE_KEY = "specEditor.sidebarVisible";
export const TREE_FILTER_STORAGE_KEY = "specEditor.treeFilter";

/** Resolve a raw `localStorage` value into a `SidebarTab`, defaulting to
 * `"spec"` for anything unrecognized (including `null`/absent storage, or
 * a Pro section id from a session where that plugin isn't loaded).
 * `"reqs"` — the tab id's name before the 2026-09-20 rename — is treated
 * as `"spec"` rather than falling through to "unrecognized". */
export function resolveStoredSidebarTab(raw: string | null): SidebarTab {
  if (raw === "reqs") return "spec";
  if (raw && getRegisteredSectionIds().includes(raw)) return raw;
  return "spec";
}

/** SSR-safe read of the persisted sidebar tab; never throws. */
export function loadSidebarTab(): SidebarTab {
  if (typeof window === "undefined") return "spec";
  try {
    return resolveStoredSidebarTab(window.localStorage.getItem(SIDEBAR_TAB_STORAGE_KEY));
  } catch {
    return "spec";
  }
}

/** SSR-safe persist of the sidebar tab; silently no-ops if storage is
 * unavailable (private browsing, VSCode webview restrictions). */
export function saveSidebarTab(tab: SidebarTab): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(SIDEBAR_TAB_STORAGE_KEY, tab);
  } catch {
    // no-op
  }
}

/** SSR-safe read of the persisted sidebar visibility toggle. `fallback` is
 * the caller's own default (index.tsx passes `!isVscodeWebView` — visible
 * by default on the web, hidden by default in the VSCode webview) used
 * both for SSR and when nothing has been persisted yet. */
export function loadSidebarVisible(fallback: boolean): boolean {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(SIDEBAR_VISIBLE_STORAGE_KEY);
    if (raw === "1") return true;
    if (raw === "0") return false;
    return fallback;
  } catch {
    return fallback;
  }
}

/** SSR-safe persist of the sidebar visibility toggle; silently no-ops if
 * storage is unavailable. */
export function saveSidebarVisible(visible: boolean): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(SIDEBAR_VISIBLE_STORAGE_KEY, visible ? "1" : "0");
  } catch {
    // no-op
  }
}

/** SSR-safe read of the persisted Spec-tree text filter (task 9.2: "the text
 * filter is persisted"). Empty string (not `null`) when nothing's
 * persisted, so callers can feed it straight into `useState` as-is. */
export function loadTreeFilter(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.localStorage.getItem(TREE_FILTER_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

/** SSR-safe persist of the Spec-tree text filter; silently no-ops if
 * storage is unavailable. */
export function saveTreeFilter(filter: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TREE_FILTER_STORAGE_KEY, filter);
  } catch {
    // no-op
  }
}

// ──────────────────────────────────────────────────────────────────────
// Tab ↔ view-section sync (task 9.1) — a thin pass-through now that a
// "sidebar tab" and a "view section" are the same registry id; kept as
// named functions since `Sidebar.tsx`/`pages/index.tsx` call them by name.
// ──────────────────────────────────────────────────────────────────────

/** Which sidebar tab a given view mode's section maps to. */
export function sidebarTabForView(mode: ViewMode): SidebarTab {
  return sectionOfView(mode);
}

/** The default view for a sidebar tab — the first view listed under that
 * tab's section. */
export function defaultViewForSidebarTab(tab: SidebarTab): ViewMode {
  return defaultViewForSection(tab);
}
