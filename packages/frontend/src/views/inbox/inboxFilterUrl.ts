"use client";

/**
 * @implements WID-046
 *
 * URL persistence for the Owner Inbox kind/source filters (`inboxFilters.ts`
 * defines the filter state and matching logic; this module is the other
 * half — keeping that state in the screen's URL so a copied link or a page
 * refresh reproduces the same filters, per WID-046's "a link/page refresh
 * keeps the chosen set of filters").
 *
 * Two query params, both always written together so the URL never holds a
 * half-applied filter: `inboxKinds` and `inboxSources`, each a
 * comma-separated list drawn from `InboxFilterKind`/`InboxSourceKind`. An
 * absent param, an empty `inboxKinds`, or any value outside the known enum
 * falls back to `createDefaultInboxFilterState()` for that field — a stale
 * link from a build with a since-renamed kind must not crash or silently
 * hide the whole list.
 */
import { useCallback, useState } from "react";
import {
  ALL_INBOX_FILTER_KINDS,
  ALL_INBOX_SOURCE_KINDS,
  createDefaultInboxFilterState,
  type InboxFilterKind,
  type InboxFilterState,
  type InboxSourceKind,
} from "./inboxFilters";

export const INBOX_FILTER_KINDS_PARAM = "inboxKinds";
export const INBOX_FILTER_SOURCES_PARAM = "inboxSources";
export const INBOX_FILTER_QUERY_PARAM = "inboxQuery";
export const INBOX_FILTER_HANDLED_PARAM = "inboxHandled";
export const INBOX_FILTER_TEAM_PARAM = "inboxTeam";

function parseKindsParam(raw: string | null): InboxFilterKind[] | null {
  if (!raw) return null;
  const values = raw.split(",").filter(Boolean);
  const known = new Set<string>(ALL_INBOX_FILTER_KINDS);
  if (values.length === 0 || !values.every((v) => known.has(v))) return null;
  return values as InboxFilterKind[];
}

function parseSourcesParam(raw: string | null): InboxSourceKind[] | null {
  if (raw === null) return null;
  if (raw === "") return [];
  const values = raw.split(",").filter(Boolean);
  const known = new Set<string>(ALL_INBOX_SOURCE_KINDS);
  if (!values.every((v) => known.has(v))) return null;
  return values as InboxSourceKind[];
}

/**
 * Parse the kind/source filter state out of a `location.search`-shaped
 * string. Missing or invalid params fall back to the default state field by
 * field, so an invalid `inboxSources` doesn't also reset `inboxKinds`.
 */
export function parseInboxFilterStateFromSearch(search: string): InboxFilterState {
  const defaults = createDefaultInboxFilterState();
  if (!search) return defaults;
  const params = new URLSearchParams(search);
  const kinds = parseKindsParam(params.get(INBOX_FILTER_KINDS_PARAM));
  const sources = parseSourcesParam(params.get(INBOX_FILTER_SOURCES_PARAM));
  const query = params.get(INBOX_FILTER_QUERY_PARAM);
  return {
    kinds: kinds ?? defaults.kinds,
    sources: sources ?? defaults.sources,
    query: query ?? defaults.query,
    handled: params.get(INBOX_FILTER_HANDLED_PARAM) === "1",
    team: params.get(INBOX_FILTER_TEAM_PARAM) === "1",
  };
}

/**
 * Apply the filter state onto `currentSearch` (any other params on it, e.g.
 * `?view=`/`?element=`, are preserved untouched) and return the resulting
 * `location.search`-shaped string.
 */
export function serializeInboxFilterState(state: InboxFilterState, currentSearch = ""): string {
  const params = new URLSearchParams(currentSearch);
  params.set(INBOX_FILTER_KINDS_PARAM, state.kinds.join(","));
  params.set(INBOX_FILTER_SOURCES_PARAM, state.sources.join(","));
  if (state.query) {
    params.set(INBOX_FILTER_QUERY_PARAM, state.query);
  } else {
    params.delete(INBOX_FILTER_QUERY_PARAM);
  }
  if (state.handled) {
    params.set(INBOX_FILTER_HANDLED_PARAM, "1");
  } else {
    params.delete(INBOX_FILTER_HANDLED_PARAM);
  }
  if (state.team) {
    params.set(INBOX_FILTER_TEAM_PARAM, "1");
  } else {
    params.delete(INBOX_FILTER_TEAM_PARAM);
  }
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

/** Read the filter state out of the current URL — the hydrate-on-mount half. */
export function readInboxFilterStateFromUrl(win: Window = window): InboxFilterState {
  if (!win?.location) return createDefaultInboxFilterState();
  return parseInboxFilterStateFromSearch(win.location.search);
}

/**
 * Write the filter state into the current URL. `replaceState`, not `push`:
 * a filter change refines the current view rather than opening a new
 * navigable place, so Back should not have to step through every filter
 * click one at a time.
 */
export function writeInboxFilterStateToUrl(state: InboxFilterState, win: Window = window): void {
  if (!win?.history?.replaceState || !win.location) return;
  const nextSearch = serializeInboxFilterState(state, win.location.search);
  const nextUrl = `${win.location.pathname}${nextSearch}${win.location.hash}`;
  try {
    win.history.replaceState(win.history.state, "", nextUrl);
  } catch {
    // Locked-down History API in some embeddings — filters still apply for
    // the current session, they just won't survive a refresh there.
  }
}

/**
 * React state for the inbox filters, hydrated once from the URL on mount
 * and written back to the URL on every change.
 */
export function useInboxFilterUrlState(
  win: Window | undefined = typeof window === "undefined" ? undefined : window,
): [InboxFilterState, (next: InboxFilterState) => void] {
  const [state, setState] = useState<InboxFilterState>(() =>
    win ? readInboxFilterStateFromUrl(win) : createDefaultInboxFilterState(),
  );

  const setFilters = useCallback(
    (next: InboxFilterState) => {
      setState(next);
      if (win) writeInboxFilterStateToUrl(next, win);
    },
    [win],
  );

  return [state, setFilters];
}
