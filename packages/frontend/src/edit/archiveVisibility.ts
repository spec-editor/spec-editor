/**
 * @implements REQ-023
 *
 * Archive visibility for full-text search results: deprecated and archived
 * elements are hidden by default and come back only when the "Show
 * archive" flag is set (each one then carries `archived: true` so the view can
 * mark it). A query that is exactly an element's id always finds that
 * element, whatever the flag says.
 */
import type { ElementSearchResult } from "./types";

export interface ArchiveVisibilityOptions {
  showArchive?: boolean;
  query?: string;
}

export interface VisibleSearchResult extends ElementSearchResult {
  /** True for a deprecated/archived element shown via the flag or exact id. */
  archived: boolean;
}

/** @implements REQ-023 — status `deprecated`/`archived` or an archive flag. */
export function isArchivedOrDeprecated(el: Pick<ElementSearchResult, "status" | "archived" | "attributes">): boolean {
  if (el.status === "deprecated" || el.status === "archived") return true;
  if (el.archived === true) return true;
  return el.attributes?.archived === true;
}

/**
 * @implements REQ-023 — the one element set the Spec tree renders AND counts
 * from: deprecated/archived elements are left out unless `showArchive` is on
 * or `query` is an exact match for that element's id, so every aspect/node
 * counter matches the rows actually shown.
 */
export function visibleTreeElements<
  T extends Pick<ElementSearchResult, "status" | "archived" | "attributes"> & { id?: string },
>(
  elements: T[],
  { showArchive = false, query = "" }: ArchiveVisibilityOptions = {},
): T[] {
  if (showArchive) return elements;
  const trimmed = query.trim();
  return elements.filter(
    (e) =>
      !isArchivedOrDeprecated(e) ||
      (trimmed.length > 0 && typeof e.id === "string" && isExactIdMatch(e.id, trimmed)),
  );
}

export interface OpsTreeGroup<T> {
  key: string;
  /** Leaf elements directly under the root node. */
  items?: T[];
  /** Grouped leaves (e.g. sources by phase, breakpoints by status). */
  subgroups?: Record<string, T[]>;
}

export interface VisibleOpsTreeGroup<T> {
  key: string;
  items: (T & { archived: boolean })[];
  subgroups: Record<string, (T & { archived: boolean })[]>;
  /** Root counter: visible leaf elements under the node, never subgroups. */
  count: number;
}

/**
 * @implements REQ-023 — the Ops tree's root nodes: deprecated/archived leaves
 * are dropped (and so left out of the root counter) unless `showArchive` is
 * on, in which case they stay and carry `archived: true` for the marker.
 */
export function visibleOpsTree<T extends Pick<ElementSearchResult, "status" | "archived" | "attributes">>(
  groups: OpsTreeGroup<T>[],
  { showArchive = false }: ArchiveVisibilityOptions = {},
): VisibleOpsTreeGroup<T>[] {
  const mark = (list: T[] = []) =>
    visibleTreeElements(list, { showArchive }).map((e) => ({ ...e, archived: isArchivedOrDeprecated(e) }));
  return groups.map(({ key, items, subgroups }) => {
    const visibleItems = mark(items);
    const visibleSubgroups = Object.fromEntries(Object.entries(subgroups ?? {}).map(([k, v]) => [k, mark(v)]));
    const count = visibleItems.length + Object.values(visibleSubgroups).reduce((n, v) => n + v.length, 0);
    return { key, items: visibleItems, subgroups: visibleSubgroups, count };
  });
}

function isExactIdMatch(id: string, query: string): boolean {
  return id.toLowerCase() === query.trim().toLowerCase();
}

/**
 * @implements REQ-023 — filter `search_elements` results: drop deprecated/
 * archived ones unless `showArchive` is on or the query is their exact id.
 */
export function filterSearchResults(
  results: ElementSearchResult[],
  query: string,
  { showArchive = false }: ArchiveVisibilityOptions = {},
): VisibleSearchResult[] {
  const visible: VisibleSearchResult[] = [];
  for (const r of results) {
    const archived = isArchivedOrDeprecated(r);
    if (archived && !showArchive && !isExactIdMatch(r.id, query)) continue;
    visible.push({ ...r, archived });
  }
  return visible;
}
