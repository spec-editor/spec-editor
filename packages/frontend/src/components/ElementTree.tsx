"use client";

/**
 * ElementTree (WID-014) — the sidebar's aspect/element tree.
 * @implements REQ-192 — filtered counts name their filters.
 *
 * @implements COM-509 — permanent left tree; filters, selection context and
 * counters all come from the one page-load element read.
 * @implements CON-020 — the tree's own loading state is finite and
 * retryable: it renders the shared `LoadingState`, which gives up after the
 * configured limit and offers a retry, and its error state offers the same
 * button. Both re-run the `list_all_elements` read in place, with no page
 * reload.
 * @implements COM-1334 — `filter_traced_elements` (the «logging enabled» filter)
 * and `mark_traced_element` (row mark), fed by the MCP tool `list_trace`.
 * @implements REQ-055 — the tree's captions (loading message, filter
 * placeholder and tips, "only this aspect") come from
 * `config/ui-presentation.json`, in the one declared interface language.
 */
import { countLabel } from "@/graph/countLabel";
import { selectElementState } from "@/graph/elementState";
import { useEffect, useState, useMemo, useCallback, useRef, type CSSProperties } from "react";
import { useMcp } from "@/mcp/McpContext";
import { TracedMark, useTracedElementIds } from "@/mcp/tracedElements";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import { fetchElementTree, listLoadWindowLeft, reloadElementTree } from "@/mcp/elementList";
import { LoadingState, ErrorBanner, EmptyState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { isArchivedOrDeprecated, visibleTreeElements } from "@/edit/archiveVisibility";

/** Aspect group caption in the interface language (REQ-055). */
function aspectLabel(aspect: string): string {
  const key = `aspect_${aspect}`;
  const label = uiText(key);
  return label === key ? uiText("aspectUnknown", { aspect }) : label;
}
import { TruncatedLabel } from "@/components/TruncatedLabel";
import { STATUS_COLORS } from "@/styles/theme";
import { loadTreeFilter, saveTreeFilter } from "@/components/sidebar/model";
import { readTreeFilterStateFromUrl, writeTreeFilterStateToUrl } from "@/components/sidebar/treeFilterUrl";
import {
  allNodeIds,
  ancestorsOf,
  buildAspectForest,
  withDeprecatedParentPlaceholders,
  flattenVisible,
  loadExpandedAspects,
  loadExpandedNodes,
  nodesById,
  pruneForestToMatches,
  saveExpandedAspects,
  saveExpandedNodes,
  type TreeNode,
} from "@/components/sidebar/treeModel";

/** `CSS.escape` with a manual fallback (older/non-browser test
 * environments) — element/aspect ids are attribute-selector values here,
 * not identifiers, so this only needs to be correct, not fast. */
function cssEscape(value: string): string {
  if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
    return CSS.escape(value);
  }
  return value.replace(/["\\]/g, "\\$&");
}

interface SpecElement {
  id: string;
  aspect: string;
  element_type: string;
  title: string;
  status: string;
  archived?: boolean;
  attributes?: { archived?: boolean; kind?: string };
  parent?: string | null;
  children?: string[];
  placeholder?: boolean;
  /** @implements REQ-038 — WID-061's "no relations" state, set by
   * `list_all_elements` on every element. */
  is_unlinked?: boolean;
}

/** What `list_all_elements` returns for the tree's own (unfiltered) read. */
interface TreeListResult {
  elements: SpecElement[];
  unlinked_count?: number;
}

interface Props {
  onSelectElement?: (id: string) => void;
  selectedId?: string;
  className?: string;
  /**
   * The currently active aspect (`diagramAspect` in `pages/index.tsx`,
   * set by the aspect chip when the sidebar is collapsed, or by this
   * tree's own aspect header — `onSelectAspect` below — when it's open)
   * — task 9.2 ("the tree follows the aspect"): whenever this changes, the
   * matching group expands (collapsing the others, unless the user has
   * since manually toggled something — kept simple per the task's own
   * DoD: "click on "Modules" -> the Modules group expands and is shown first")
   * and scrolls into view. `null`/absent leaves the tree's expand state
   * alone (no aspect selected yet). Also drives which group's header
   * gets the `.active` styling (owner decision 2026-09-20 #1).
   */
  focusAspect?: string | null;
  /** Methodology-declared aspect order (owner decision #2) — e.g.
   * `index.tsx`'s `aspects` state, built from `get_methodology`'s own
   * `aspects` list order. Groups sort by this order; an aspect absent
   * from it (shouldn't happen) sorts after the known ones, alphabetically.
   * `undefined`/`[]` falls back to the pre-existing alphabetical sort. */
  aspectOrder?: string[];
  /** Clicking an aspect group's header (owner decision #1) — the tree
   * itself always expands that group (see `selectAspect` below); this
   * callback is `index.tsx`'s `handleSelectAspect`, which additionally
   * puts the aspect on the diagram and switches to Diagram view if
   * needed, mirroring what the (now hidden-while-the-sidebar-is-open)
   * aspect chip used to do on click. */
  onSelectAspect?: (aspect: string) => void;
  /**
   * SCR-008 AC-3: an external navigation request (the Validation panel's
   * Orphans/Coverage metric cards, or a heatmap aspect cell) to apply this
   * tree's own "Unlinked" (WID-061) and "Only this aspect" filters. A new
   * object — even with the same field values as before — re-applies them,
   * so clicking the same card twice still re-asserts the filter; `null`/
   * absent leaves whatever the user has already set alone. This is a
   * one-shot push, not two-way binding: toggling the filters by hand here
   * afterwards doesn't write back to the caller.
   */
  filterRequest?: { unlinkedOnly: boolean; onlyThisAspect: boolean } | null;
  /** WID-062: opens the Element Lineage Dialog rooted at this row's
   * element, one of this widget's two entry points (the other is
   * `ElementDetail`'s own button). Omitting it (no callback wired yet)
   * simply hides the per-row action. */
  onOpenLineage?: (id: string) => void;
}

/** @implements WID-080 */
const TREE_ROW_LIMIT = 200;

// @implements DSC-020
// @implements STE-022
export function ElementTree({
  onSelectElement,
  selectedId,
  className,
  focusAspect,
  aspectOrder,
  onSelectAspect,
  filterRequest,
  onOpenLineage,
}: Props) {
  const mcp = useMcp();
  const [allEls, setEls] = useState<SpecElement[]>([]);
  // @implements REQ-023 — "Show archive" (URL-backed); off hides deprecated/
  // archived elements everywhere in the tree, counters included.
  const [showArchive, setShowArchive] = useState(() =>
    typeof window === "undefined" ? false : !!readTreeFilterStateFromUrl(window).showArchive,
  );
  // WID-061 (URL persistence): the URL wins over `localStorage` for the
  // text filter when both are present — a deep link (e.g. the Orphans
  // card, once it's written its own filter into the URL) must reproduce
  // that exact filter rather than whatever this browser had saved before.
  const [filter, setFilter] = useState(() => {
    if (typeof window === "undefined") return loadTreeFilter();
    return readTreeFilterStateFromUrl(window).filter || loadTreeFilter();
  });
  const els = useMemo(
    () => visibleTreeElements(allEls, { showArchive, query: filter }),
    [allEls, showArchive, filter],
  );
  // @implements COM-1306.place_under_hidden_parent
  const forestEls = useMemo(
    () => withDeprecatedParentPlaceholders(els, allEls),
    [els, allEls],
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Aspect-group expand state, restored from `localStorage` the way the
  // VS Code extension restores `specEditor.expandedAspects`
  // (`sidebar/treeModel.ts`'s `loadExpandedAspects`). With nothing saved
  // the first aspect opens on load, as before; with a saved set the load
  // and the first `focusAspect` leave it in place.
  const [restoredAspects] = useState<boolean>(() => loadExpandedAspects().size > 0);
  const [expanded, setExpanded] = useState<Set<string>>(() => loadExpandedAspects());
  const filterExpansionSnapshotRef = useRef<Set<string> | null>(null);
  const keepRestoredOnFocusRef = useRef(restoredAspects);
  // Node-level expand state within an aspect (owner defect fix: nested
  // elements, not a flat list — see `sidebar/treeModel.ts`'s docstring).
  // Roots collapsed by default, as in the VS Code extension; whatever
  // was previously expanded is restored from `localStorage`.
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(() => loadExpandedNodes());
  const [onlyThisAspect, setOnlyThisAspect] = useState(() =>
    typeof window === "undefined" ? false : readTreeFilterStateFromUrl(window).aspect !== null,
  );
  // WID-061 ("Unlinked"): `unlinkedCount` is the badge shown on the
  // toggle itself — read straight off `list_all_elements`'s own
  // `unlinked_count` (computed server-side regardless of the
  // `unlinked_only` param, src/agents/tools.py), so the badge is live even
  // before the toggle is switched on.
  const [unlinkedOnly, setUnlinkedOnly] = useState(() =>
    typeof window === "undefined" ? false : readTreeFilterStateFromUrl(window).unlinkedOnly,
  );
  const [unlinkedCount, setUnlinkedCount] = useState(0);
  const tracedIds = useTracedElementIds();
  const [tracedOnly, setTracedOnly] = useState(false);
  // @implements COM-509 — "delivery status" filter: one
  // of `element.status`'s own values (draft/reviewed/confirmed/deprecated),
  // read straight off the same `list_all_elements` response as everything
  // else here — no second round-trip. `null` shows every status.
  const [statusFilter, setStatusFilter] = useState<string | null>(() =>
    typeof window === "undefined" ? null : readTreeFilterStateFromUrl(window).status,
  );
  // WID-080: first render budget — a group paints at most this many rows
  // until "Show more" raises its limit (filtered views are never capped).
  const [rowLimits, setRowLimits] = useState<Record<string, number>>({});
  const containerRef = useRef<HTMLDivElement>(null);

  // `load` only re-fetches + replaces `els` — it deliberately never
  // touches `loading`/`expanded` itself, so the SSE-triggered refresh
  // below (any `write_element`/`delete_element` anywhere — task 9.6's
  // EditToolbar/ElementDetail included) updates the tree's contents
  // silently instead of re-collapsing groups the user has open or
  // flashing the full-panel loading state on every edit. `expandedNodes`
  // is untouched here too, for the same reason.
  //
  // REQ-038: the first (mount) read goes through the shared page-load
  // fetch — the tree, the validation panel and the diagram now share one
  // `list_all_elements` round-trip instead of one each. `reload` is the
  // refresh-after-change path below: it drops that shared cache first, so
  // an SSE-announced write is actually refetched. Both read the light
  // `fields: "tree"` list — only what a row shows;.
  const load = useCallback(async () => {
    return fetchElementTree<TreeListResult>(mcp);
  }, [mcp]);
  const reload = useCallback(async () => {
    return reloadElementTree<TreeListResult>(mcp);
  }, [mcp]);

  // CON-020: bumped by the retry button of the loading/error state, so a
  // load the user saw fail or stall runs again — in place, with no page
  // reload. A retry deliberately goes through `reload` (drops the shared
  // page-load result), since repeating a cached failure is not a retry.
  const [reloadNonce, setReloadNonce] = useState(0);
  const retry = useCallback(() => setReloadNonce((n) => n + 1), []);

  useEffect(() => {
    let c = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const r = await (reloadNonce === 0 ? load() : reload());
        if (!c) {
          setEls(r.elements ?? []);
          setUnlinkedCount(r.unlinked_count ?? 0);
          const f = r.elements?.[0]?.aspect;
          if (f && !restoredAspects) setExpanded(new Set([f]));
        }
      } catch (e: any) {
        if (!c) setError(e.message);
      } finally {
        if (!c) setLoading(false);
      }
    })();
    return () => {
      c = true;
    };
  }, [load, reload, reloadNonce]);

  // WID-061: the actual set of unlinked-element ids, used to filter rows
  // once the toggle is on.
  //
  // @implements REQ-038 — derived from `els` (the page load's single
  // `list_all_elements` response) via each element's own `is_unlinked`
  // flag. It used to be a
  // second `unlinked_only: true` round-trip, which made a deep link with
  // the filter already on (the Orphans card writes it into the URL) cost
  // two calls on one page load.
  const unlinkedIds = useMemo(
    () => new Set(els.filter((e) => e.is_unlinked).map((e) => e.id)),
    [els],
  );

  // Refresh silently on any element write (task 9.6: create/edit/delete
  // from the web UI itself fires this same event — see `pages/index.tsx`'s
  // `handleElementCreated`/`handleElementChanged`). `useSseEvents` no-ops
  // in the VSCode webview (see its own docstring); that surface already
  // gets its own `elementsChanged`/`refreshDiagram` postMessage handling
  // one level up.
  //
  // Note for both handlers below: `load()` only re-fetches + replaces
  // `els` (see its own comment above) — `selectedId` is a prop owned by
  // the parent and `expanded`/`expandedNodes` are separate state neither
  // handler touches, so the refetch never collapses/deselects anything.
  const journalReloadTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    return () => {
      if (journalReloadTimerRef.current) clearTimeout(journalReloadTimerRef.current);
    };
  }, []);
  useSseEvents({
    onElementUpdated: useCallback((data: { source?: string }) => {
      // A journal-mirrored event (see `useSseEvents`'s `source` doc
      // comment) is also delivered via `onJournalEvent` below, which
      // already debounces its own refetch — skip it here so a single
      // journal `element/*` event doesn't trigger two reloads.
      if (data.source === "journal") return;
      reload()
        .then((r) => {
          setEls(r.elements ?? []);
          setUnlinkedCount(r.unlinked_count ?? 0);
        })
        .catch(() => {
          // Best-effort refresh — keep showing the last good tree.
        });
    }, [reload]),
    // Any journal-tailed `element/*` event (src/mcp/sse_journal.py) — the
    // generic safety net alongside `onElementUpdated` above: it also
    // covers a not-yet-listed element (e.g. a new SRC-* a plugin just
    // created) that `onElementUpdated`'s per-id notify might not reach,
    // and it's now the ONLY handler for a journal-sourced event (see the
    // early return above). Debounced: a burst of journal events (e.g. a
    // bulk pipeline run) collapses into a single refetch instead of one
    // per event.
    onJournalEvent: useCallback(
      (data: JournalSseEvent) => {
        if (!data.kind?.startsWith("element/")) return;
        if (journalReloadTimerRef.current) clearTimeout(journalReloadTimerRef.current);
        // @implements REQ-099 — a journal event during the load waits for the
        // load window's end instead of repeating the load's list read.
        journalReloadTimerRef.current = setTimeout(() => {
          reload()
            .then((r) => {
              setEls(r.elements ?? []);
              setUnlinkedCount(r.unlinked_count ?? 0);
                })
            .catch(() => {
              // Best-effort refresh — keep showing the last good tree.
            });
        }, Math.max(300, listLoadWindowLeft(mcp)));
      },
      [mcp, reload],
    ),
  });

  // SCR-008 AC-3: apply an external filter request (Orphans/Coverage
  // metric cards, a heatmap aspect cell) on top of whatever's already set.
  useEffect(() => {
    if (!filterRequest) return;
    setUnlinkedOnly(filterRequest.unlinkedOnly);
    setOnlyThisAspect(filterRequest.onlyThisAspect);
  }, [filterRequest]);

  // Persist the text filter (task 9.2: "the text filter is persisted").
  useEffect(() => {
    saveTreeFilter(filter);
  }, [filter]);

  // WID-061: mirror the three filters into the URL on every change,
  // regardless of whether they changed from a user click, typing, or an
  // external `filterRequest` (the Orphans/Coverage cards) — so the URL
  // always reflects what's currently on screen and a reload or copied link
  // reproduces it. `onlyThisAspect` only means something in the URL paired
  // with WHICH aspect (`focusAspect` — this component doesn't own that
  // selection, `pages/index.tsx`'s `diagramAspect` does).
  useEffect(() => {
    if (typeof window === "undefined") return;
    writeTreeFilterStateToUrl(
      {
        unlinkedOnly,
        filter,
        aspect: onlyThisAspect ? focusAspect ?? null : null,
        status: statusFilter,
        showArchive,
      },
      window,
    );
  }, [unlinkedOnly, filter, onlyThisAspect, focusAspect, statusFilter, showArchive]);

  // Persist the node expand-state (this task).
  useEffect(() => {
    saveExpandedNodes(expandedNodes);
  }, [expandedNodes]);

  // Persist the open aspect groups on every change (VS Code:
  // `_saveExpandedState` on every expand/collapse).
  useEffect(() => {
    saveExpandedAspects(expanded);
  }, [expanded]);

  const groups = useMemo(() => {
    const m = new Map<string, SpecElement[]>();
    for (const e of els) {
      const a = e.aspect || "unknown";
      if (!m.has(a)) m.set(a, []);
      m.get(a)!.push(e);
    }
    // Owner decision #2: methodology order, not alphabetical — an aspect
    // absent from `aspectOrder` (shouldn't happen) sorts after every
    // known one, alphabetically among themselves.
    const order = aspectOrder ?? [];
    const rank = (aspect: string) => {
      const i = order.indexOf(aspect);
      return i === -1 ? order.length : i;
    };
    return [...m.entries()]
      .map(([a, e]) => ({ aspect: a, elements: e }))
      .sort((a, b) => rank(a.aspect) - rank(b.aspect) || a.aspect.localeCompare(b.aspect));
  }, [els, aspectOrder]);

  // Which aspect groups survive `onlyThisAspect` + the text filter, and
  // (for a text filter) which element ids within a surviving group
  // actually match — `g.elements` always stays the group's *full*,
  // unfiltered element list so the aspect header's count reflects the
  // total elements of the aspect even while filtering; `matchIds` is
  // `null` when there's no active text filter.
  // WID-061: `unlinkedOnly` combines with the text
  // filter and the aspect scope by logical AND — an element must pass every
  // active filter, and an aspect group with zero surviving elements is
  // dropped entirely (same "hide empty groups" rule the text filter already
  // has).
  // @implements STE-023
  const matchedGroups = useMemo(() => {
    let gs = groups;
    if (onlyThisAspect && focusAspect) {
      gs = gs.filter((g) => g.aspect === focusAspect);
    }
    if (!filter && !unlinkedOnly && !statusFilter && !tracedOnly) {
      return gs.map((g) => ({ ...g, matchIds: null as Set<string> | null }));
    }
    const lo = filter.toLowerCase();
    return gs
      .map((g) => {
        const matchIds = new Set(
          g.elements
            .filter((e) => !filter || e.id.toLowerCase().includes(lo) || e.title.toLowerCase().includes(lo))
            .filter((e) => !unlinkedOnly || unlinkedIds.has(e.id))
            .filter((e) => !statusFilter || e.status === statusFilter)
            .filter((e) => !tracedOnly || tracedIds.has(e.id))
            .map((e) => e.id),
        );
        return { ...g, matchIds };
      })
      .filter((g) => g.matchIds.size > 0);
  }, [groups, filter, onlyThisAspect, focusAspect, unlinkedOnly, unlinkedIds, statusFilter, tracedOnly, tracedIds]);

  // Keep the aspect expansion as browsing state while text search merely
  // reveals groups for the duration of the search. Other filters remain
  // ordinary browsing filters and do not alter this snapshot.
  useEffect(() => {
    if (filter.trim()) {
      if (filterExpansionSnapshotRef.current === null) {
        filterExpansionSnapshotRef.current = new Set(expanded);
      }
      return;
    }
    const snapshot = filterExpansionSnapshotRef.current;
    if (snapshot !== null) {
      filterExpansionSnapshotRef.current = null;
      setExpanded(snapshot);
    }
  }, [filter, expanded]);

  // Build each surviving aspect's nested forest (task: "the tree should
  // nest" — nesting instead of a flat list) and turn it into the flat
  // list of rows this component actually renders:
  //   - no text filter: the plain browse view, respecting `expandedNodes`.
  //   - text filter active: matches + their ancestors only
  //     (`pruneForestToMatches`), fully expanded (`allNodeIds`) — "the
  //     matching subtree auto-expanded" — with non-matching ancestor
  //     rows flagged `isContext` for the dimmed `element-item--context`
  //     style.
  // `fullById` always comes from the *unpruned* forest so the "(N)"
  // badge keeps reporting the true structural child count even when a
  // filter is currently hiding some of those children.
  // @implements WID-079 — counters count exactly the elements shown for the
  // active status filter (aspect: matchIds; node: pruned children).
  const displayGroups = useMemo(() => {
    return matchedGroups.map((g) => {
      const forest = buildAspectForest(forestEls, g.aspect);
      const fullById = nodesById(forest);
      let rows: { node: TreeNode<SpecElement>; isContext: boolean }[];
      if (g.matchIds) {
        const pruned = pruneForestToMatches(forest, g.matchIds);
        rows = flattenVisible(pruned, allNodeIds(pruned)).map((node) => ({
          node,
          isContext: !g.matchIds!.has(node.el.id),
        }));
      } else {
        rows = flattenVisible(forest, expandedNodes).map((node) => ({ node, isContext: false }));
      }
      return {
        aspect: g.aspect,
        totalCount: g.matchIds ? g.matchIds.size : g.elements.length,
        filtering: !!g.matchIds,
        rows,
        fullById,
      };
    });
  }, [matchedGroups, forestEls, expandedNodes]);

  // A text search temporarily reveals matching aspect groups. Keep this
  // separate from `expanded`, which represents the user's browsing state
  // and is persisted for restoration when the search is cleared.
  const revealedAspects = useMemo(
    () => new Set(displayGroups.filter((g) => g.filtering).map((g) => g.aspect)),
    [displayGroups],
  );

  // ── Task 9.2: tree follows the aspect ────────────────────────────
  // Selecting an aspect (the chip, when visible, or this tree's own
  // header — `selectAspect` above) expands that aspect's group and
  // collapses the others, then scrolls the group's header into view.
  // "Unless pinned open" is intentionally not implemented (kept simple
  // per the task's own DoD).
  useEffect(() => {
    if (!focusAspect) return;
    if (keepRestoredOnFocusRef.current) {
      // The page's initial aspect must not wipe the groups restored from
      // the previous load — add it to them instead, this once.
      keepRestoredOnFocusRef.current = false;
      setExpanded((p) => (p.has(focusAspect) ? p : new Set(p).add(focusAspect)));
    } else {
      setExpanded(new Set([focusAspect]));
    }
    // Wait for the (possibly newly-expanded) group to render before
    // scrolling to it.
    const id = requestAnimationFrame(() => {
      const el = containerRef.current?.querySelector(
        `[data-aspect-header="${cssEscape(focusAspect)}"]`,
      );
      el?.scrollIntoView({ block: "nearest" });
    });
    return () => cancelAnimationFrame(id);
  }, [focusAspect]);

  // Selecting an element (tree click, diagram click, or a deep link)
  // highlights it (`.selected`, already handled below) and scrolls it
  // into view — making sure its aspect group AND every ancestor node
  // along the way are expanded first, WITHOUT collapsing any other group
  // or node (unlike the aspect-chip effect above). A diagram click on a
  // nested component (e.g. COM-002, several levels under its module)
  // must reveal it even if none of its ancestors were expanded before.
  useEffect(() => {
    if (!selectedId) return;
    const el = els.find((e) => e.id === selectedId);
    if (el) {
      setExpanded((p) => (p.has(el.aspect) ? p : new Set(p).add(el.aspect)));
      const ancestors = ancestorsOf(forestEls, el.id);
      if (ancestors.length > 0) {
        setExpandedNodes((p) => {
          const missing = ancestors.filter((aid) => !p.has(aid));
          if (missing.length === 0) return p;
          const n = new Set(p);
          for (const aid of missing) n.add(aid);
          return n;
        });
      }
    }
    const raf = requestAnimationFrame(() => {
      const btn = containerRef.current?.querySelector(
        `[data-element-id="${cssEscape(selectedId)}"]`,
      );
      btn?.scrollIntoView({ block: "nearest" });
    });
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, els]);

  // @implements STE-024
  const toggle = useCallback(
    (a: string) =>
      setExpanded((p) => {
        const n = new Set(p);
        n.has(a) ? n.delete(a) : n.add(a);
        return n;
      }),
    [],
  );

  // Owner decision #1: clicking an aspect header (anywhere except its own
  // chevron, see below) selects that aspect AND expands it — never
  // collapses, even if the caller's own `focusAspect` was already this
  // aspect (so the `focusAspect` effect above wouldn't itself re-expand
  // something the user had since manually collapsed).
  const selectAspect = useCallback(
    (a: string) => {
      setExpanded((p) => (p.has(a) ? p : new Set(p).add(a)));
      onSelectAspect?.(a);
    },
    [onSelectAspect],
  );

  const toggleNode = useCallback(
    (id: string) =>
      setExpandedNodes((p) => {
        const n = new Set(p);
        n.has(id) ? n.delete(id) : n.add(id);
        return n;
      }),
    [],
  );

  // WID-061: "Reset filters" — clears the text filter, the
  // aspect scope and the unlinked-only toggle
  // together (same label/behavior as the Inbox filter bar's own reset
  // button).
  const resetFilters = useCallback(() => {
    setFilter("");
    setOnlyThisAspect(false);
    setUnlinkedOnly(false);
    setStatusFilter(null);
    setTracedOnly(false);
    setShowArchive(false);
  }, []);
  const hasActiveFilters =
    !!filter || onlyThisAspect || unlinkedOnly || !!statusFilter || tracedOnly || showArchive;

  // @implements COM-509 — the set of delivery statuses actually present,
  // in a fixed order (matching `STATUS_COLORS`) rather than first-seen —
  // so the dropdown's option order doesn't shuffle as the tree refreshes.
  const availableStatuses = useMemo(() => {
    const present = new Set(els.map((e) => e.status));
    return Object.keys(STATUS_COLORS).filter((s) => present.has(s));
  }, [els]);

  // CON-020: the sidebar's spinner is bounded by `LoadingState`'s own limit
  // and both states offer the same in-place retry — the tree can no longer
  // sit on "loading elements" forever when the MCP server does not answer.
  const shownCount = displayGroups.reduce((sum, g) => sum + g.totalCount, 0);
  const countVars = { shown: shownCount, total: allEls.length };
  const countTip = uiText("treeCountTip", {
    ...countVars,
    filters: [
      uiText(showArchive ? "treeCountArchiveIncluded" : "treeCountArchiveHidden"),
      filter && uiText("treeCountSearch", { text: filter }),
      onlyThisAspect && focusAspect && uiText("treeCountAspect", { aspect: focusAspect }),
      unlinkedOnly && uiText("treeCountUnlinked"),
      statusFilter && uiText("treeCountStatus", { status: statusFilter }),
      tracedOnly && uiText("treeCountLogging"),
    ].filter(Boolean).join("; "),
  });

  if (loading)
    return (
      <LoadingState
        message={uiText("treeLoading")}
        source={uiText("sourceElementList")}
        onRetry={retry}
      />
    );
  if (error) return <ErrorBanner message={error} onRetry={retry} />;

  return (
    <div className={`panel tree ${className || ""}`} data-spec-id="WID-014">
      <div className="tree-search" data-spec-id="CON-140">
        <div className="tree-filter-input-wrap" style={{ position: "relative", display: "flex", flex: "1 1 100%", minWidth: 0 }}>
          <input
            style={{ flex: 1, minWidth: 0, paddingRight: filter ? 96 : undefined }}
            placeholder={uiText("treeFilterPlaceholder", countVars)}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && filter) {
                e.preventDefault();
                setFilter("");
              }
            }}
            data-spec-id="WID-004"
            data-tip={uiText("treeFilterTip")}
          />
          <span
            data-testid="spec-count"
            data-spec-id="CON-138"
            data-count={shownCount}
            data-count-label={countLabel(shownCount, "shown", allEls.length)}
            data-tip={countTip}
            aria-label={countTip}
            role="status"
            style={{
              position: "absolute",
              right: 26,
              top: 0,
              bottom: 0,
              display: "flex",
              alignItems: "center",
              opacity: 0.6,
              fontSize: "0.85em",
              pointerEvents: filter ? "auto" : "none",
            }}
          >
            {filter ? uiText("treeCount", countVars) : null}
          </span>
          {filter && (
            <button
              type="button"
              className="tree-filter-clear"
              data-spec-id="CON-141"
              data-testid="tree-filter-clear"
              aria-label={uiText("treeFilterClear")}
              data-tip={uiText("treeFilterClear")}
              onClick={() => setFilter("")}
            >
              ×
            </button>
          )}
        </div>
        {focusAspect && (
          <button
            className={`toolbar-btn tree-only-aspect-toggle ${onlyThisAspect ? "active" : ""}`}
            onClick={() => setOnlyThisAspect((v) => !v)}
            data-tip={uiText("treeOnlyAspectTip", { aspect: focusAspect })}
            data-testid="tree-only-aspect-toggle"
          >
            {uiText("treeOnlyAspect")}
          </button>
        )}
        <select
          className="toolbar-btn tree-status-filter"
          value={statusFilter ?? ""}
          onChange={(e) => setStatusFilter(e.target.value || null)}
          data-testid="tree-status-filter"
          data-tip={uiText("treeStatusTip")}
        >
          <option value="">{uiText("treeAllStatuses")}</option>
          {availableStatuses.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <button
          type="button"
          className={`toolbar-btn tree-unlinked-toggle ${unlinkedOnly ? "active" : ""}`}
          onClick={() => setUnlinkedOnly((v) => !v)}
          data-spec-id="WID-061"
          data-testid="tree-unlinked-toggle"
          data-tip={uiText("treeUnlinkedTip")}
        >
          {uiText("treeUnlinked")}
          <span className="tree-unlinked-toggle-badge">{unlinkedCount}</span>
        </button>
        <button
          type="button"
          className={`toolbar-btn tree-traced-toggle ${tracedOnly ? "active" : ""}`}
          onClick={() => setTracedOnly((v) => !v)}
          aria-pressed={tracedOnly}
          data-testid="tree-traced-toggle"
        >
          {uiText("treeLoggingEnabled")}
        </button>
        <button
          type="button"
          className={`toolbar-btn tree-archive-toggle ${showArchive ? "active" : ""}`}
          onClick={() => setShowArchive((v) => !v)}
          data-testid="tree-archive-toggle"
          aria-pressed={showArchive}
        >
          {uiText("treeShowArchive")}
        </button>
        <button
          type="button"
          className="toolbar-btn tree-reset-filters"
          onClick={resetFilters}
          disabled={!hasActiveFilters}
          data-testid="tree-reset-filters"
          data-tip={uiText("treeResetFiltersTip")}
        >
          {uiText("treeResetFilters")}
        </button>
      </div>
      <div className="tree-list" ref={containerRef}>
        {displayGroups.length === 0 && unlinkedOnly && (
          <EmptyState message={uiText("treeEmptyAllLinked")} />
        )}
        {displayGroups.length === 0 && !unlinkedOnly && (
          <EmptyState message={uiText("treeEmpty")} />
        )}
        {displayGroups.map((g) => (
          <div key={g.aspect} className="aspect-group">
            <div
              className={`aspect-header${focusAspect === g.aspect ? " active" : ""}`}
              role="button"
              tabIndex={0}
              onClick={() => selectAspect(g.aspect)}
              onKeyDown={(e) => {
                if (e.key !== "Enter" && e.key !== " ") return;
                e.preventDefault();
                selectAspect(g.aspect);
              }}
              data-aspect-header={g.aspect}
              data-testid={`tree-aspect-${g.aspect}`}
              data-spec-id="WID-005"
              data-tip={uiText("treeAspectTip")}
            >
              <button
                type="button"
                className="aspect-chevron"
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(g.aspect);
                }}
                data-tip={uiText("treeGroupToggleTip", { count: g.totalCount })}
                aria-label={uiText("treeGroupToggleTip", { count: g.totalCount })}
              >
                {expanded.has(g.aspect) || revealedAspects.has(g.aspect) ? "▼" : "▶"}
              </button>
              <TruncatedLabel
                className="aspect-label"
                text={aspectLabel(g.aspect)}
              />
              <TruncatedLabel className="aspect-count" text={String(g.totalCount)} />
            </div>
            {(expanded.has(g.aspect) || revealedAspects.has(g.aspect)) &&
              g.rows
                .filter(
                  ({ node }, i) =>
                    g.filtering ||
                    i < (rowLimits[g.aspect] ?? TREE_ROW_LIMIT) ||
                    node.el.id === selectedId,
                )
                .map(({ node, isContext }) => {
                const el = node.el;
                // Chevron reflects what's actually expandable/expanded
                // in the *current* (possibly pruned) view; the "(N)"
                // badge below instead always reports the true
                // structural child count from the unpruned forest.
                const hasVisibleChildren = node.children.length > 0;
                const nodeExpanded = g.filtering || expandedNodes.has(el.id);
                const structuralChildCount = g.filtering
                  ? node.children.length
                  : g.fullById.get(el.id)?.children.length ?? 0;
                return (
                  <div
                    key={el.id}
                    className={`element-item${selectedId === el.id ? " selected" : ""}${
                      isContext ? " element-item--context" : ""
                    }${el.placeholder ? " element-item--placeholder" : ""}`}
                    style={{ "--tree-depth": node.depth } as CSSProperties}
                    // @implements STE-025
                    onClick={el.placeholder ? undefined : () => onSelectElement?.(el.id)}
                    aria-disabled={el.placeholder || undefined}
                    data-placeholder={el.placeholder ? "deprecated-parent" : undefined}
                    data-element-id={el.id}
                  >
                    {hasVisibleChildren ? (
                      <button
                        className="tree-node-toggle"
                        data-testid={`tree-node-toggle-${el.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          toggleNode(el.id);
                        }}
                        data-tip={uiText("treeNodeToggleTip")}
                        aria-label={uiText("treeNodeToggleTip")}
                      >
                        {nodeExpanded ? "▼" : "▶"}
                      </button>
                    ) : (
                      <span className="tree-node-toggle-spacer" aria-hidden="true" />
                    )}
                    <span
                      className="element-dot"
                      style={{
                        background:
                          STATUS_COLORS[el.status] || STATUS_COLORS.draft,
                      }}
                      data-tip={uiText("treeStatusDotTip", { status: el.status })}
                      data-spec-id="WID-006"
                      data-testid={`tree-state-${el.id}`}
                      data-state-label={selectElementState({ status: el.status }).label}
                    />
                    <span className="element-id">{el.id}</span>
                    <TruncatedLabel className="element-title" text={el.title} />
                    {tracedIds.has(el.id) ? <TracedMark testId={`tree-traced-mark-${el.id}`} /> : null}
                    {isArchivedOrDeprecated(el) || el.placeholder ? (
                      <TruncatedLabel
                        className="element-archived-badge"
                        data-testid="tree-element-archived-badge"
                        text={uiText("treeArchivedMarker")}
                      />
                    ) : null}
                    {structuralChildCount ? (
                      <span
                        className="element-children"
                        data-testid={`tree-node-count-${el.id}`}
                        data-tip={uiText("treeChildCountTip", { count: structuralChildCount })}
                      >
                        ({structuralChildCount})
                      </span>
                    ) : null}
                    {onOpenLineage && (
                      <button
                        type="button"
                        className="element-lineage-btn"
                        data-spec-id="WID-062"
                        data-testid={`tree-lineage-btn-${el.id}`}
                        data-tip={uiText("treeLineageTip")}
                        aria-label={uiText("treeLineageTip")}
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenLineage(el.id);
                        }}
                      >
                        🌳
                      </button>
                    )}
                  </div>
                );
              })}
            {expanded.has(g.aspect) &&
              !g.filtering &&
              g.rows.length > (rowLimits[g.aspect] ?? TREE_ROW_LIMIT) && (
                <button
                  type="button"
                  className="toolbar-btn tree-show-more"
                  data-testid={`tree-show-more-${g.aspect}`}
                  onClick={() =>
                    setRowLimits((p) => ({
                      ...p,
                      [g.aspect]: (p[g.aspect] ?? TREE_ROW_LIMIT) + TREE_ROW_LIMIT,
                    }))
                  }
                >
                  Show more ({g.rows.length - (rowLimits[g.aspect] ?? TREE_ROW_LIMIT)})
                </button>
              )}
          </div>
        ))}
      </div>
    </div>
  );
}
