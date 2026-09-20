"use client";
import { useEffect, useState, useMemo, useCallback, useRef, type CSSProperties } from "react";
import { useMcp } from "@/mcp/McpContext";
import { useSseEvents } from "@/mcp/useSseEvents";
import { LoadingState, ErrorBanner, EmptyState } from "@/components/ui";
import { STATUS_COLORS, ASPECT_LABELS } from "@/styles/theme";
import { loadTreeFilter, saveTreeFilter } from "@/components/sidebar/model";
import {
  allNodeIds,
  ancestorsOf,
  buildAspectForest,
  flattenVisible,
  loadExpandedNodes,
  nodesById,
  pruneForestToMatches,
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
  parent?: string | null;
  children?: string[];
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
}

export function ElementTree({
  onSelectElement,
  selectedId,
  className,
  focusAspect,
  aspectOrder,
  onSelectAspect,
}: Props) {
  const mcp = useMcp();
  const [els, setEls] = useState<SpecElement[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Aspect-group expand state (unchanged from before this task).
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  // Node-level expand state within an aspect (owner defect fix: nested
  // elements, not a flat list — see `sidebar/treeModel.ts`'s docstring).
  // Roots collapsed by default, as in the VS Code extension; whatever
  // was previously expanded is restored from `localStorage`.
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(() => loadExpandedNodes());
  const [filter, setFilter] = useState(() => loadTreeFilter());
  const [onlyThisAspect, setOnlyThisAspect] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  // `load` only re-fetches + replaces `els` — it deliberately never
  // touches `loading`/`expanded` itself, so the SSE-triggered refresh
  // below (any `write_element`/`delete_element` anywhere — task 9.6's
  // EditToolbar/ElementDetail included) updates the tree's contents
  // silently instead of re-collapsing groups the user has open or
  // flashing the full-panel loading state on every edit. `expandedNodes`
  // is untouched here too, for the same reason.
  const load = useCallback(async () => {
    return mcp.callToolJson<{ elements: SpecElement[] }>(
      "list_all_elements",
      {},
    );
  }, [mcp]);

  useEffect(() => {
    let c = false;
    (async () => {
      setLoading(true);
      try {
        const r = await load();
        if (!c) {
          setEls(r.elements ?? []);
          const f = r.elements?.[0]?.aspect;
          if (f) setExpanded(new Set([f]));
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
  }, [load]);

  // Refresh silently on any element write (task 9.6: create/edit/delete
  // from the web UI itself fires this same event — see `pages/index.tsx`'s
  // `handleElementCreated`/`handleElementChanged`). `useSseEvents` no-ops
  // in the VSCode webview (see its own docstring); that surface already
  // gets its own `elementsChanged`/`refreshDiagram` postMessage handling
  // one level up.
  useSseEvents({
    onElementUpdated: useCallback(() => {
      load()
        .then((r) => setEls(r.elements ?? []))
        .catch(() => {
          // Best-effort refresh — keep showing the last good tree.
        });
    }, [load]),
  });

  // Persist the text filter (task 9.2: "the text filter is persisted").
  useEffect(() => {
    saveTreeFilter(filter);
  }, [filter]);

  // Persist the node expand-state (this task).
  useEffect(() => {
    saveExpandedNodes(expandedNodes);
  }, [expandedNodes]);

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
  const matchedGroups = useMemo(() => {
    let gs = groups;
    if (onlyThisAspect && focusAspect) {
      gs = gs.filter((g) => g.aspect === focusAspect);
    }
    if (!filter) {
      return gs.map((g) => ({ ...g, matchIds: null as Set<string> | null }));
    }
    const lo = filter.toLowerCase();
    return gs
      .map((g) => {
        const matchIds = new Set(
          g.elements
            .filter((e) => e.id.toLowerCase().includes(lo) || e.title.toLowerCase().includes(lo))
            .map((e) => e.id),
        );
        return { ...g, matchIds };
      })
      .filter((g) => g.matchIds.size > 0);
  }, [groups, filter, onlyThisAspect, focusAspect]);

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
  const displayGroups = useMemo(() => {
    return matchedGroups.map((g) => {
      const forest = buildAspectForest(els, g.aspect);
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
        totalCount: g.elements.length,
        filtering: !!g.matchIds,
        rows,
        fullById,
      };
    });
  }, [matchedGroups, els, expandedNodes]);

  // ── Task 9.2: tree follows the aspect ────────────────────────────
  // Selecting an aspect (the chip, when visible, or this tree's own
  // header — `selectAspect` above) expands that aspect's group and
  // collapses the others, then scrolls the group's header into view.
  // "Unless pinned open" is intentionally not implemented (kept simple
  // per the task's own DoD).
  useEffect(() => {
    if (!focusAspect) return;
    setExpanded(new Set([focusAspect]));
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
      const ancestors = ancestorsOf(els, el.id);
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

  if (loading) return <LoadingState message="Loading elements..." />;
  if (error) return <ErrorBanner message={error} />;

  return (
    <div className={`panel tree ${className || ""}`} data-spec-id="WID-014">
      <div className="tree-search">
        <input
          placeholder="Filter elements..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          data-spec-id="WID-004"
          data-tip="Filter the tree to elements whose ID or title contains this text."
        />
        {focusAspect && (
          <button
            className={`toolbar-btn tree-only-aspect-toggle ${onlyThisAspect ? "active" : ""}`}
            onClick={() => setOnlyThisAspect((v) => !v)}
            data-tip={`Show only elements in the "${focusAspect}" aspect, hiding the rest of the tree.`}
            data-testid="tree-only-aspect-toggle"
          >
            Only this aspect
          </button>
        )}
      </div>
      <div className="tree-list" ref={containerRef}>
        {displayGroups.length === 0 && <EmptyState message="No elements found" />}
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
              data-tip="Show this aspect on the diagram and expand its elements below."
            >
              <button
                type="button"
                className="aspect-chevron"
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(g.aspect);
                }}
                data-tip={`Expand or collapse this group without changing the diagram (${g.totalCount} elements).`}
              >
                {expanded.has(g.aspect) ? "▼" : "▶"}
              </button>
              <span className="aspect-label">
                {ASPECT_LABELS[g.aspect] || `📦 ${g.aspect}`}
              </span>
              <span className="aspect-count">{g.totalCount}</span>
            </div>
            {expanded.has(g.aspect) &&
              g.rows.map(({ node, isContext }) => {
                const el = node.el;
                // Chevron reflects what's actually expandable/expanded
                // in the *current* (possibly pruned) view; the "(N)"
                // badge below instead always reports the true
                // structural child count from the unpruned forest.
                const hasVisibleChildren = node.children.length > 0;
                const nodeExpanded = g.filtering || expandedNodes.has(el.id);
                const structuralChildCount = g.fullById.get(el.id)?.children.length ?? 0;
                return (
                  <div
                    key={el.id}
                    className={`element-item${selectedId === el.id ? " selected" : ""}${
                      isContext ? " element-item--context" : ""
                    }`}
                    style={{ "--tree-depth": node.depth } as CSSProperties}
                    onClick={() => onSelectElement?.(el.id)}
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
                        data-tip="Expand or collapse this element's children."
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
                      title={el.status}
                      data-spec-id="WID-006"
                    />
                    <span className="element-id">{el.id}</span>
                    <span className="element-title">{el.title}</span>
                    {structuralChildCount ? (
                      <span className="element-children">
                        ({structuralChildCount})
                      </span>
                    ) : null}
                  </div>
                );
              })}
          </div>
        ))}
      </div>
    </div>
  );
}
