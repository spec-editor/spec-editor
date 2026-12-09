/**
 * @implements WID-046
 *
 * Filter state and filtering logic for the Owner Inbox list: a kind filter
 * (question/gate/blocked/failed/answered-closed, multi-select, defaulting to
 * every kind except answered-closed) AND-combined with a source filter
 * (run/agent/delivery element). Both filters act on rows already loaded in
 * the screen — there is no refetch, only a client-side derivation of the
 * visible subset and its count.
 *
 * Source options are not hardcoded: `getAvailableInboxSourceKinds` derives
 * the selectable set from the rows actually present, so a source category
 * with no current rows never shows up as a choice.
 */

export type InboxFilterKind = "question" | "gate" | "blocked" | "failed" | "answered-closed";

export const ALL_INBOX_FILTER_KINDS: readonly InboxFilterKind[] = [
  "question",
  "gate",
  "blocked",
  "failed",
  "answered-closed",
];

/** Default kind selection: every kind is active except answered-closed. */
export const DEFAULT_INBOX_FILTER_KINDS: readonly InboxFilterKind[] = ALL_INBOX_FILTER_KINDS.filter(
  (kind) => kind !== "answered-closed",
);

export type InboxSourceKind = "run" | "agent" | "delivery-element";

export const ALL_INBOX_SOURCE_KINDS: readonly InboxSourceKind[] = ["run", "agent", "delivery-element"];

/** Minimal row shape the filters need — independent of the full details/list row types. */
export interface InboxFilterableRow {
  id: string;
  kind: InboxFilterKind;
  sourceKind?: InboxSourceKind;
  /** SRC-BUG-801: an agent already handles it; listed only behind the «handled by agents» control. */
  handled?: boolean;
}

export interface InboxFilterState {
  kinds: InboxFilterKind[];
  sources: InboxSourceKind[];
  /** Free-text search over a row's identifier; empty means no restriction. */
  query: string;
  /** SRC-BUG-801 «Show handled by agents»: also list rows no live person must decide. */
  handled: boolean;
  /** WID-046 chip «Team and technical»: also list team-audience and technical questions. */
  team: boolean;
}

/** `sources` starts empty, meaning "no source restriction" until the owner picks one. */
export function createDefaultInboxFilterState(): InboxFilterState {
  return { kinds: [...DEFAULT_INBOX_FILTER_KINDS], sources: [], query: "", handled: false, team: false };
}

/** Source categories actually present in the currently loaded rows, in canonical order. */
export function getAvailableInboxSourceKinds(rows: readonly InboxFilterableRow[]): InboxSourceKind[] {
  const present = new Set(rows.map((row) => row.sourceKind).filter((kind): kind is InboxSourceKind => kind != null));
  return ALL_INBOX_SOURCE_KINDS.filter((kind) => present.has(kind));
}

export interface InboxFilterResult<T extends InboxFilterableRow> {
  rows: T[];
  count: number;
}

/**
 * Applies the kind and source filters together (AND). An empty `sources`
 * selection is not a restriction — it means every source passes.
 */
export function filterInboxRows<T extends InboxFilterableRow>(
  rows: readonly T[],
  filters: InboxFilterState,
): InboxFilterResult<T> {
  const query = filters.query.trim().toLowerCase();
  const filtered = rows.filter((row) => {
    if (row.handled && !filters.handled) return false;
    if (!filters.kinds.includes(row.kind)) return false;
    if (filters.sources.length > 0 && (row.sourceKind == null || !filters.sources.includes(row.sourceKind))) {
      return false;
    }
    if (query && !row.id.toLowerCase().includes(query)) return false;
    return true;
  });
  return { rows: filtered, count: filtered.length };
}
