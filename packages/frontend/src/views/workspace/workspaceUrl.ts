"use client";

/**
 * @implements SCR-020
 *
 * URL state for the Workspace screen's tabs (`?view=workspace&tab=<...>`).
 * Unlike the Owner Inbox filters (`views/inbox/inboxFilterUrl.ts`, which
 * `replaceState`s because a filter change refines the current place), a tab
 * switch here opens a genuinely different place — SCR-020 requires the
 * browser Back button to restore the previously active tab — so this
 * module `pushState`s a history entry per switch and listens for
 * `popstate` to stay in sync when the user navigates Back/Forward.
 */
import { useCallback, useEffect, useState } from "react";

export const WORKSPACE_TABS = ["stand", "files", "agents", "remote"] as const;
export type WorkspaceTab = (typeof WORKSPACE_TABS)[number];

const TAB_PARAM = "tab";
const DEFAULT_TAB: WorkspaceTab = "stand";

function isWorkspaceTab(value: string | null): value is WorkspaceTab {
  return !!value && (WORKSPACE_TABS as readonly string[]).includes(value);
}

/** Read the active tab out of a `location.search`-shaped string; an absent
 * or unrecognized `tab` param falls back to `"stand"`, per SCR-020. */
export function parseWorkspaceTabFromSearch(search: string): WorkspaceTab {
  const tab = new URLSearchParams(search).get(TAB_PARAM);
  return isWorkspaceTab(tab) ? tab : DEFAULT_TAB;
}

/** Apply `tab` onto `currentSearch` (any other params already on it, e.g.
 * `?view=workspace`, are preserved untouched). */
export function serializeWorkspaceTab(tab: WorkspaceTab, currentSearch = ""): string {
  const params = new URLSearchParams(currentSearch);
  params.set(TAB_PARAM, tab);
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

/** Read the active tab off `win.location.search`; never throws. */
export function readWorkspaceTabFromUrl(win: Window = window): WorkspaceTab {
  if (!win?.location) return DEFAULT_TAB;
  return parseWorkspaceTabFromSearch(win.location.search);
}

/** Push `tab` onto the URL as a new history entry. No-ops when `tab` is
 * already active, so re-clicking the current tab doesn't grow the history
 * stack with duplicate entries a single Back press would have to skip. */
export function pushWorkspaceTabToUrl(tab: WorkspaceTab, win: Window = window): void {
  if (!win?.history?.pushState || !win.location) return;
  if (readWorkspaceTabFromUrl(win) === tab) return;
  const nextSearch = serializeWorkspaceTab(tab, win.location.search);
  const nextUrl = `${win.location.pathname}${nextSearch}${win.location.hash}`;
  try {
    win.history.pushState(win.history.state, "", nextUrl);
  } catch {
    // Locked-down History API in some embeddings — the tab still switches
    // for the current session, it just won't be Back-navigable there.
  }
}

/**
 * React state for the active Workspace tab: hydrated once from the URL on
 * mount, pushed back to the URL (a new, Back-navigable history entry) on
 * every change, and re-synced from the URL on `popstate` — the browser
 * Back/Forward buttons move between previously pushed tabs without a page
 * reload.
 */
export function useWorkspaceTabUrlState(
  win: Window | undefined = typeof window === "undefined" ? undefined : window,
): [WorkspaceTab, (next: WorkspaceTab) => void] {
  const [tab, setTab] = useState<WorkspaceTab>(() => (win ? readWorkspaceTabFromUrl(win) : DEFAULT_TAB));

  useEffect(() => {
    if (!win) return;
    const onPopState = () => setTab(readWorkspaceTabFromUrl(win));
    win.addEventListener("popstate", onPopState);
    return () => win.removeEventListener("popstate", onPopState);
  }, [win]);

  const setActiveTab = useCallback(
    (next: WorkspaceTab) => {
      setTab(next);
      if (win) pushWorkspaceTabToUrl(next, win);
    },
    [win],
  );

  return [tab, setActiveTab];
}
