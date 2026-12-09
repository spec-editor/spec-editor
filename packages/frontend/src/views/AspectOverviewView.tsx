"use client";

/** The aspect overview has its own Design × Graph tab alongside Model and Traces.
 * @implements WID-081 @implements WID-083 @implements WID-085 @implements WID-086
 */
import { useEffect, useMemo, useState } from "react";
import { ErrorBanner, LoadingState } from "@/components/ui";
import { buildGraph } from "@/graph/model";
import { applyHealth, computeHealth } from "@/graph/health";
import type { ElementSummary } from "@/graph/types";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList, reloadElementList } from "@/mcp/elementList";
import type { ViewComponentProps } from "@/shell/types";
import { AspectOverview } from "./AspectOverview";
import { AspectTreemap } from "./AspectTreemap";
import { parseTreeFilterStateFromSearch } from "@/components/sidebar/treeFilterUrl";
import { isTraceElement } from "./traceScope";

export function AspectOverviewView({ selectedId, onSelect }: ViewComponentProps) {
  const mcp = useMcp();
  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setError(null);
    setElements(null);
    const load = attempt ? reloadElementList : fetchElementList;
    load<{ elements: ElementSummary[] }>(mcp).then(
      result => { if (live) setElements((result.elements ?? []).filter(isTraceElement)); },
      reason => { if (live) setError(reason instanceof Error ? reason.message : String(reason)); },
    );
    return () => { live = false; };
  }, [mcp, attempt]);
  // The tree writes its filter to the URL with replaceState (no event), so poll it.
  const [search, setSearch] = useState(() => window.location.search);
  useEffect(() => {
    const sync = () => setSearch(window.location.search);
    const timer = window.setInterval(sync, 400);
    window.addEventListener("popstate", sync);
    return () => { window.clearInterval(timer); window.removeEventListener("popstate", sync); };
  }, []);
  // @implements WID-128 @implements WID-142 — shared code-index bindings count as code.
  const [bound, setBound] = useState<ReadonlySet<string>>(new Set());
  useEffect(() => {
    if (!elements?.length) return;
    let live = true;
    mcp
      .callToolJson<{ by_element?: Record<string, { bindings?: unknown[] }> }>("code_bindings", { element_ids: elements.map(e => e.id) })
      .then(r => { if (live) setBound(new Set(Object.entries(r.by_element ?? {}).filter(([, v]) => v.bindings?.length).map(([id]) => id))); })
      .catch(() => { if (live) setBound(new Set()); });
    return () => { live = false; };
  }, [mcp, elements]);
  const fullModel = useMemo(() => {
    const graph = buildGraph(elements ?? []);
    return { ...applyHealth(graph, computeHealth(graph, bound)), bound };
  }, [elements, bound]);
  // Follow the tree: the selected element's subtree, then the tree filter.
  const scoped = useMemo(() => {
    const all = elements ?? [];
    const f = parseTreeFilterStateFromSearch(search);
    const q = f.filter.trim().toLowerCase();
    const degree = new Map(fullModel.nodes.map(n => [n.id, n.degree]));
    let keep = all;
    if (selectedId && all.some(e => e.id === selectedId)) {
      const inside = new Set([selectedId]);
      for (let grew = true; grew;) {
        grew = false;
        for (const e of all) {
          if (!inside.has(e.id) && e.parent && inside.has(e.parent)) { inside.add(e.id); grew = true; }
        }
      }
      keep = keep.filter(e => inside.has(e.id));
    }
    return keep.filter(e =>
      (!f.aspect || e.aspect === f.aspect)
      && (!f.status || e.status === f.status)
      && (!f.unlinkedOnly || !degree.get(e.id))
      && (!q || e.id.toLowerCase().includes(q) || (e.title ?? "").toLowerCase().includes(q)));
  }, [elements, fullModel, selectedId, search]);
  const model = useMemo(() => {
    const ids = new Set(scoped.map(e => e.id));
    return {
      ...fullModel,
      nodes: fullModel.nodes.filter(n => ids.has(n.id)),
      edges: fullModel.edges.filter(e => ids.has(e.source) && ids.has(e.target)),
    };
  }, [fullModel, scoped]);
  const aspect = elements?.find(element => element.id === selectedId)?.aspect
    ?? (elements?.some(element => element.aspect === selectedId) ? selectedId : null);
  return (
    <div data-spec-id="SCR-009" data-testid="view-overview" style={{ height: "100%", overflow: "hidden", display: "flex", flexDirection: "column" }}>
      {error ? <ErrorBanner message={error} onRetry={() => setAttempt(value => value + 1)} />
        : elements ? (
          <>
            <AspectOverview elements={scoped} model={model} aspect={aspect} onSelect={onSelect} />
            <AspectTreemap elements={scoped} model={model} aspect={aspect} />
          </>
        )
        : <LoadingState message="Loading aspect overview…" />}
    </div>
  );
}
