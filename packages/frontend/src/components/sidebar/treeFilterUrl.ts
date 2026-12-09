"use client";

/**
 * @implements WID-061
 * @implements WID-063
 *
 * URL persistence for the Spec tree's WID-061/WID-063 filters — "Unlinked"
 * (unlinked-only), the text
 * search and the "only this aspect" scope — so a reload or a copied link
 * reproduces the same filtered tree ("the filter state is reflected in the
 * URL/view state, so a click on the Orphans card (SCR-008) opens the
 * tree with the filter already on"). Mirrors `views/inbox/inboxFilterUrl.ts`'s
 * read/write pair for the same reason: `?view=`/`?element=`
 * (`routing/deeplink.ts`) and any other existing query params are preserved
 * untouched.
 *
 * `ElementTree.tsx` owns all its filter states itself (`filter`,
 * `unlinkedOnly`, `onlyThisAspect`) and reads/writes this
 * module directly — no parent coordination needed for those. The one
 * exception is WHICH aspect `onlyThisAspect` scopes to (`focusAspect`, a
 * prop the tree doesn't own): `pages/index.tsx` reads `aspect` from here
 * once, on its own initial "which diagram aspect to start on" resolution,
 * so a fresh deep link (no prior session) restores the right aspect before
 * the tree ever renders it.
 */

export const TREE_UNLINKED_PARAM = "unlinked";
export const TREE_FILTER_PARAM = "filter";
export const TREE_ONLY_ASPECT_PARAM = "onlyAspect";
/** @implements COM-509 — the tree's delivery-status filter ("delivery
 * status": draft/reviewed/confirmed/deprecated), mirrored into the URL
 * the same way as the other tree filters. */
export const TREE_STATUS_PARAM = "status";
/** @implements REQ-023 — "Show archive" toggle. */
export const TREE_ARCHIVE_PARAM = "archive";

export interface TreeFilterUrlState {
  unlinkedOnly: boolean;
  filter: string;
  /** Aspect `onlyThisAspect` is scoped to, or `null` when it's off. */
  aspect: string | null;
  /** @implements COM-509 — delivery status (`element.status`) the tree is
   * scoped to, or `null` when every status is shown. */
  status: string | null;
  /** @implements REQ-023 */
  showArchive?: boolean;
}

const DEFAULT_STATE: TreeFilterUrlState = {
  unlinkedOnly: false,
  filter: "",
  aspect: null,
  status: null,
  showArchive: false,
};

/** Parse the tree filter state out of a `location.search`-shaped string. */
export function parseTreeFilterStateFromSearch(search: string): TreeFilterUrlState {
  if (!search) return DEFAULT_STATE;
  const params = new URLSearchParams(search);
  return {
    unlinkedOnly: params.get(TREE_UNLINKED_PARAM) === "1",
    filter: params.get(TREE_FILTER_PARAM) ?? "",
    aspect: params.get(TREE_ONLY_ASPECT_PARAM) || null,
    status: params.get(TREE_STATUS_PARAM) || null,
    showArchive: params.get(TREE_ARCHIVE_PARAM) === "1",
  };
}

/**
 * Apply the filter state onto `currentSearch` (any other params on it, e.g.
 * `?view=`/`?element=`, are preserved untouched) and return the resulting
 * `location.search`-shaped string. A field at its "off" default (`false`/
 * `""`/`null`) is omitted rather than written as an empty/`0` param, so the
 * URL stays clean when no filter is active.
 */
export function serializeTreeFilterState(state: TreeFilterUrlState, currentSearch = ""): string {
  const params = new URLSearchParams(currentSearch);
  if (state.unlinkedOnly) params.set(TREE_UNLINKED_PARAM, "1");
  else params.delete(TREE_UNLINKED_PARAM);
  if (state.filter) params.set(TREE_FILTER_PARAM, state.filter);
  else params.delete(TREE_FILTER_PARAM);
  if (state.aspect) params.set(TREE_ONLY_ASPECT_PARAM, state.aspect);
  else params.delete(TREE_ONLY_ASPECT_PARAM);
  if (state.status) params.set(TREE_STATUS_PARAM, state.status);
  else params.delete(TREE_STATUS_PARAM);
  if (state.showArchive) params.set(TREE_ARCHIVE_PARAM, "1");
  else params.delete(TREE_ARCHIVE_PARAM);
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

/** Read the filter state out of the current URL — the hydrate-on-mount half. */
export function readTreeFilterStateFromUrl(win: Window = window): TreeFilterUrlState {
  if (!win?.location) return DEFAULT_STATE;
  return parseTreeFilterStateFromSearch(win.location.search);
}

/**
 * Write the filter state into the current URL. `replaceState`, not `push`:
 * a filter change refines the current tree view rather than opening a new
 * navigable place, so Back should not have to step through every filter
 * click one at a time.
 */
export function writeTreeFilterStateToUrl(state: TreeFilterUrlState, win: Window = window): void {
  if (!win?.history?.replaceState || !win.location) return;
  const nextSearch = serializeTreeFilterState(state, win.location.search);
  const nextUrl = `${win.location.pathname}${nextSearch}${win.location.hash}`;
  try {
    win.history.replaceState(win.history.state, "", nextUrl);
  } catch {
    // Locked-down History API in some embeddings — the filter still
    // applies for the current session, it just won't survive a refresh.
  }
}
