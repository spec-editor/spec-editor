/**
 * Shared `list_all_elements` fetch — one request per page load.
 * @implements REQ-392 — share the full answer with the tree and stop on the last page.
 *
 * @implements REQ-038 — "no more than one list_all_elements per web UI
 * page load". Every component that needs the element list goes
 * through `fetchElementList` instead of calling the tool on its own
 * client, so the first caller of a page load does the round-trip and all
 * later ones share it — the in-flight promise while it is still pending,
 * the resolved value afterwards. Profiling recorded three independent
 * calls per Spec page load (tree + validation panel + diagram/detail);
 * they now collapse into one. The list is always fetched unfiltered, so
 * that one response serves every reader: views that show a subset select
 * client-side on the per-element flags it carries.
 *
 * @implements REQ-036 — the two round-trips this removes came out of the
 * page's end-to-end warm-load budget.
 *
 * Freshness is explicit, not time-based: `invalidateElementList()` drops
 * the cache so the next `fetchElementList` refetches. It is called
 * wherever the list can have changed — an element write/delete from this
 * UI, an `element_updated`/journal `element/*` SSE event, a project
 * switch, and the IDE bridge's `elementsChanged`/`projectLoaded`
 * messages. `reloadElementList` is the invalidate-then-fetch pair used
 * by those refresh paths.
 *
 * Two lists, one cache each. `fetchElementTree` is the light one —
 * `list_all_elements` with `fields: "tree"`: id, title, status,
 * element_type, aspect, parent, children and the `is_unlinked`/
 * `has_suspect_relationships` flags, without the relationships, tags,
 * covered_by and derived_from that made up most of the full answer. It is
 * what the first page load reads (the tree, the validation panel, title
 * and id lookups, the reports that only count or filter elements).
 * `fetchElementList` is the full list, for the views that draw links
 * (trace map, interaction view, cross-aspect report) and for plugins; it
 * is fetched only when such a view opens. `invalidateElementList` drops
 * both, since a model change makes both stale.
 */

import type { RequestOptions } from "./McpClient";

/** Minimal MCP client shape used here — `McpClient` or a test double. */
export interface ElementListClient {
  callToolJson<T = unknown>(
    tool: string,
    args: Record<string, unknown>,
    options?: RequestOptions,
  ): Promise<T>;
}

/** This page load's one fetch — the in-flight promise while it is still
 * pending, the resolved value afterwards, `null` before the first caller
 * and after an invalidation. There is deliberately no per-arguments cache:
 * a second, filtered call (e.g. `unlinked_only: true`) would be a second
 * round-trip for the same page load, so the filtered views select
 * client-side off the flag this one unfiltered list already carries
 * (`is_unlinked`). */
interface SharedList {
  /** The `list_all_elements` arguments of this list. */
  args: Record<string, unknown>;
  cached: Promise<unknown> | null;
  reloading: Promise<unknown> | null;
  trailing: Promise<unknown> | null;
}

const fullList: SharedList = { args: {}, cached: null, reloading: null, trailing: null };
const treeList: SharedList = { args: { fields: "tree" }, cached: null, reloading: null, trailing: null };
/** @implements REQ-393 — keep polling the read that supplied the initial tree. */
let treeFromFull = false;

// This cache shares each generation across all readers. A fresh generation
// (especially after a card timeout) must start a fresh transport request,
// even while an older reader is still waiting for its batch to answer.
const LIST_REQUEST: RequestOptions = { coalesce: false };

/** @implements REQ-214 — assemble byte-bounded tree pages into one shared tree. */
async function fetchTreePages<T>(mcp: ElementListClient): Promise<T> {
  type Page = { elements?: unknown[]; next_offset?: number | null; error?: string };
  const first = await mcp.callToolJson<Page>("list_all_elements", treeList.args, LIST_REQUEST);
  if (first.error) throw new Error(first.error);
  const elements = [...(first.elements ?? [])];
  let next = first.next_offset;
  let previous = 0;
  while (next != null) {
    if (next <= previous) throw new Error("Element tree pagination did not advance");
    previous = next;
    const page = await mcp.callToolJson<Page>("list_all_elements", { ...treeList.args, offset: next }, LIST_REQUEST);
    if (page.error) throw new Error(page.error);
    elements.push(...(page.elements ?? []));
    next = page.next_offset;
  }
  return { ...first, elements, next_offset: undefined } as T;
}

/** How long after a screen's list answer a pipeline write still counts as its load. */
export const LOAD_WINDOW_MS = 10_000;
const loadedAt = new WeakMap<ElementListClient, number>();

/** Start the client's load window at its first read; the answer, arriving later, moves it. */
function openLoadWindow<T>(mcp: ElementListClient, read: Promise<T>): Promise<T> {
  if (!loadedAt.has(mcp)) {
    const mark = () => void loadedAt.set(mcp, Date.now());
    mark();
    read.then(mark, mark);
  }
  return read;
}

/**
 * Milliseconds a journal-driven refresh of the list still waits, so that a
 * pipeline write during the load does not repeat `list_all_elements`.
 *
 * @implements REQ-099
 */
export function listLoadWindowLeft(mcp: ElementListClient): number {
  const at = loadedAt.get(mcp);
  return at === undefined ? 0 : Math.max(0, at + LOAD_WINDOW_MS - Date.now());
}

let heldInvalidation: ReturnType<typeof setTimeout> | null = null;

/**
 * Drop the cached lists for a journal event: at once, or at the end of the
 * load window, so a panel mounting during the load shares the load's answer.
 *
 * @implements REQ-099
 */
export function invalidateElementListAfterLoad(mcp: ElementListClient): void {
  const wait = listLoadWindowLeft(mcp);
  if (wait === 0) invalidateElementList();
  else heldInvalidation ??= setTimeout(() => {
    heldInvalidation = null;
    invalidateElementList();
  }, wait);
}

function fetchShared<T>(list: SharedList, mcp: ElementListClient, immediate = false): Promise<T> {
  if (list.cached) return list.cached as Promise<T>;
  // @implements REQ-073 — the light list waits one task before it asks: a
  // view that needs the full list usually mounts in the same commit as the
  // tree readers (run × image: the strip and the trace map), and the full
  // answer, a superset, then serves both — one `list_all_elements` per mount.
  // Explicit reloads (`immediate = true`) run straight away instead of waiting
  // for a sibling mount in the same commit.
  const call: Promise<T> =
    list === treeList && !immediate
      ? new Promise<void>((resolve) => setTimeout(resolve, 0)).then(() => {
          treeFromFull = fullList.cached !== null;
          return fullList.cached ? (fullList.cached as Promise<T>) : fetchTreePages<T>(mcp);
        })
      : list === treeList
        ? fetchTreePages<T>(mcp)
        : mcp.callToolJson<T>("list_all_elements", list.args, LIST_REQUEST);
  // @implements REQ-010 — no fallback for a server that predates `fields`:
  // a refused light list is a failure, not a cue to read the full one.
  const answered = call.then((answer) => {
    // COM-515: a full-list response can also serve the tree and lineage.
    // Reject tool-level JSON errors before sharing or caching either list,
    // so every reader can show its source error and retry the batch.
    const error = (answer as { error?: string } | null)?.error;
    if (error) throw new Error(error);
    if (list === fullList && list.cached === pending) {
      if (!treeList.cached) treeFromFull = true;
      treeList.cached = Promise.resolve(withTreeDefaults(answer));
    }
    return list === treeList ? withTreeDefaults(answer) as T : answer;
  });
  const pending: Promise<T> = answered
    .catch((e) => {
      // A failed fetch must not be remembered — otherwise every later
      // caller of this page load would inherit the same rejection.
      if (list.cached === pending) list.cached = null;
      throw e;
    });
  list.cached = pending;
  return pending;
}

/**
 * Force a refetch and share the fresh result with later callers.
 *
 * @implements REQ-073 — reloads are coalesced to one call per burst: while
 * a reload is in flight, every further caller shares a single trailing
 * reload (so a change arriving mid-flight is still picked up) instead of
 * issuing one `list_all_elements` per component or journal event.
 */
function reloadShared<T>(list: SharedList, mcp: ElementListClient): Promise<T> {
  if (!list.reloading) {
    invalidateElementList();
    const run: Promise<T> = fetchShared<T>(list, mcp, true);
    const clear = () => {
      if (list.reloading === run) list.reloading = null;
    };
    list.reloading = run;
    run.then(clear, clear);
    return run;
  }
  if (!list.trailing) {
    const next: Promise<T> = list.reloading
      .catch(() => undefined)
      .then(() => {
        list.trailing = null;
        list.reloading = null;
        return reloadShared<T>(list, mcp);
      });
    list.trailing = next;
  }
  return list.trailing as Promise<T>;
}

/**
 * The full element list (relationships included), fetched at most once per
 * page load — and only by a view that draws links.
 */
export function fetchElementList<T>(mcp: ElementListClient): Promise<T> {
  return openLoadWindow(mcp, fetchShared<T>(fullList, mcp));
}

/**
 * The light element list (`fields: "tree"`), fetched at most once per page
 * load — what the tree and every reader that needs no links use.
 */
export function fetchElementTree<T>(mcp: ElementListClient): Promise<T> {
  // @implements REQ-073 — the full list is a superset of the light one: when
  // a view already asked for it, the tree readers share that answer instead
  // of a second `list_all_elements` on the same mount.
  if (!treeList.cached && fullList.cached) {
    treeFromFull = true;
    return openLoadWindow(mcp, fullList.cached as Promise<T>);
  }
  return openLoadWindow(mcp, fetchShared<T>(treeList, mcp));
}

/** A tree row's keys the server leaves out while they hold this default. */
const TREE_DEFAULTS = {
  title: "",
  parent: null,
  children: [] as string[],
  is_unlinked: false,
  has_suspect_relationships: false,
};

/**
 * @implements REQ-050 — the `fields: "tree"` answer omits every key that
 * holds its default (false flag, no parent, no children) to stay small;
 * put them back once, so every reader sees the full row.
 */
function withTreeDefaults(answer: unknown): unknown {
  const elements = (answer as { elements?: unknown })?.elements;
  if (!Array.isArray(elements)) return answer;
  return {
    ...(answer as object),
    elements: elements.map((el) => ({ ...TREE_DEFAULTS, children: [], ...el })),
  };
}

/** Drop both cached lists — the next fetch of either refetches. */
export function invalidateElementList(): void {
  if (heldInvalidation !== null) {
    clearTimeout(heldInvalidation);
    heldInvalidation = null;
  }
  fullList.cached = null;
  treeList.cached = null;
}

/** Refetch the full list (coalesced, see `reloadShared`). */
export function reloadElementList<T>(mcp: ElementListClient): Promise<T> {
  return reloadShared<T>(fullList, mcp);
}

/** Refetch the light list (coalesced, see `reloadShared`). */
export function reloadElementTree<T>(mcp: ElementListClient): Promise<T> {
  // @implements REQ-393 — a tree first served by the full list reuses its
  // cursor, instead of starting a second full tree read on the first poll.
  if (treeFromFull) {
    return reloadShared<T>(fullList, mcp).then((answer) => {
      treeFromFull = true;
      treeList.cached = Promise.resolve(answer);
      return answer;
    });
  }
  return reloadShared<T>(treeList, mcp);
}
