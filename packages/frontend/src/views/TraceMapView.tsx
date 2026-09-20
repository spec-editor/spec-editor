"use client";

/**
 * TraceMapView — "trace map with health highlighting": requirement
 * leaves → implementation artifacts → tests/builds/deployments, colored by
 * health derived from open bugs, with integrity holes highlighted.
 *
 * This view owns all the MCP/data-fetching and filter-state wiring; the
 * graph canvas foundation (GraphCanvas/GraphToolbar/GraphInspector plus the
 * pure src/graph/* modules) is reusable by future views.
 *
 * Phase 11.3a (modular shell + Pro UI package): the Swarm/Changes and
 * other overlays this view used to compute and render directly are all
 * Pro (runtime activity plus other Pro-only capabilities). This file now
 * has zero imports from anything Pro — it renders whatever `DiagramOverlay`s
 * are registered via `shell/registry.ts`'s `registerDiagramOverlay`
 * (Trace Map's own overlay toolbar row + inspector-column extras come
 * from THEIR `toolbar`/`inspector` output, not from markup here) through
 * `shell/diagramOverlays.tsx`'s `useDiagramOverlays`. With no Pro bundle
 * loaded, `useDiagramOverlays` simply returns nothing to render — the
 * overlay toolbar row is omitted entirely (see the `hasOverlays` check
 * below), and the map behaves exactly like the pre-11.3a "no overlay
 * toggled on" state.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactFlowInstance } from "@xyflow/react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { GraphCanvas, type FlowNode, type FlowEdge } from "@/components/graph/GraphCanvas";
import { GraphToolbar } from "@/components/graph/GraphToolbar";
import { GraphInspector } from "@/components/graph/GraphInspector";
import { buildGraph } from "@/graph/model";
import { computeHealth, applyHealth, REQUIREMENT_ASPECTS } from "@/graph/health";
import { applyFilters } from "@/graph/filters";
import { layeredLayout, type Point } from "@/graph/layout";
import type { ElementSummary, GraphModel } from "@/graph/types";
import { useDiagramOverlays } from "@/shell/diagramOverlays";

export interface TraceMapViewProps {
  selectedId: string | null;
  onSelect: (id: string) => void;
  className?: string;
}

const DEFAULT_ASPECTS = new Set<string>([
  ...REQUIREMENT_ASPECTS,
  "implementation",
  "sources",
]);
// "parent" is deliberately excluded from the default — hierarchy edges add
// clutter without adding trace information, and the layered layout no
// longer relies on them to place nodes. Still toggleable in the toolbar
// since it's derived from `availableRelTypes`, not this default set.
const DEFAULT_REL_TYPES = new Set<string>([
  "implements",
  "tested_by",
  "violates",
  "deployed_to",
  "resolves",
  "builds",
]);
const BUG_ID_PREFIX = "SRC-BUG-";

/**
 * Trace Map scopes the "sources" aspect down to bug elements only — this
 * view is about tracing health from open bugs, not browsing arbitrary
 * source documents. Non-bug "sources" elements never enter this view's
 * graph at all (not just filtered out by default — there is no toggle to
 * bring them back), which keeps `buildGraph`/`applyFilters` fully generic.
 */
function isInScope(el: ElementSummary): boolean {
  return el.aspect !== "sources" || el.id.startsWith(BUG_ID_PREFIX);
}

const EMPTY_GRAPH_MODEL: GraphModel = { nodes: [], edges: [], dangling: [] };

export function TraceMapView({ selectedId, onSelect, className }: TraceMapViewProps) {
  const mcp = useMcp();

  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedAspects, setSelectedAspects] = useState<Set<string>>(DEFAULT_ASPECTS);
  const [selectedRelTypes, setSelectedRelTypes] = useState<Set<string>>(DEFAULT_REL_TYPES);
  const [search, setSearch] = useState("");
  const [onlyUnhealthy, setOnlyUnhealthy] = useState(false);
  const [onlyHoles, setOnlyHoles] = useState(false);
  const [neighborhoodDepth, setNeighborhoodDepth] = useState<number | null>(null);

  const [positions, setPositions] = useState<Map<string, Point>>(new Map());
  const [laidOutModel, setLaidOutModel] = useState<GraphModel | null>(null);

  const reactFlowRef = useRef<ReactFlowInstance<FlowNode, FlowEdge> | null>(null);

  // ── Load data ────────────────────────────────────────────────────────
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const result = await mcp.callToolJson<{ elements: ElementSummary[] }>(
          "list_all_elements",
          {},
        );
        if (!cancelled) setElements(result.elements ?? []);
      } catch (e: unknown) {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : "Failed to load elements");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  // ── Build + score health (pure, cheap even for large projects) ─────────
  const fullModel = useMemo<GraphModel | null>(() => {
    if (!elements) return null;
    const scoped = elements.filter(isInScope);
    const built = buildGraph(scoped);
    const health = computeHealth(built);
    return applyHealth(built, health);
  }, [elements]);

  const availableAspects = useMemo(() => {
    if (!fullModel) return [] as string[];
    return [...new Set(fullModel.nodes.map((n) => n.aspect))].sort();
  }, [fullModel]);

  const availableRelTypes = useMemo(() => {
    if (!fullModel) return [] as string[];
    return [...new Set(fullModel.edges.map((e) => e.relType))].sort();
  }, [fullModel]);

  // ── Apply interactive filters ────────────────────────────────────────
  const filteredModel = useMemo<GraphModel | null>(() => {
    if (!fullModel) return null;
    return applyFilters(fullModel, {
      aspects: selectedAspects,
      relTypes: selectedRelTypes,
      search,
      onlyUnhealthy,
      onlyHoles,
      neighborhoodOf:
        selectedId && neighborhoodDepth != null
          ? { id: selectedId, depth: neighborhoodDepth }
          : undefined,
    });
  }, [fullModel, selectedAspects, selectedRelTypes, search, onlyUnhealthy, onlyHoles, selectedId, neighborhoodDepth]);

  // ── Layout (async; dagre runs on the main thread) ───────────────────
  useEffect(() => {
    if (!filteredModel) return;
    let cancelled = false;
    layeredLayout.layout(filteredModel).then((pos) => {
      if (cancelled) return;
      setPositions(pos);
      setLaidOutModel(filteredModel);
    });
    return () => {
      cancelled = true;
    };
  }, [filteredModel]);

  // ── Handlers ─────────────────────────────────────────────────────────
  const toggleAspect = useCallback((aspect: string) => {
    setSelectedAspects((prev) => {
      const next = new Set(prev);
      if (next.has(aspect)) next.delete(aspect);
      else next.add(aspect);
      return next;
    });
  }, []);

  const toggleRelType = useCallback((relType: string) => {
    setSelectedRelTypes((prev) => {
      const next = new Set(prev);
      if (next.has(relType)) next.delete(relType);
      else next.add(relType);
      return next;
    });
  }, []);

  const handleFit = useCallback(() => {
    reactFlowRef.current?.fitView({ padding: 0.2, duration: 200 });
  }, []);

  const handleInit = useCallback((instance: ReactFlowInstance<FlowNode, FlowEdge>) => {
    reactFlowRef.current = instance;
  }, []);

  // ── Diagram overlays (Trace map's Swarm/Changes and other overlays, all
  // Pro — see this module's own doc comment). `overlayProps` is memoized so
  // every registered overlay's own hook only re-runs when the graph model
  // or selection actually changes, not on every TraceMapView render. ────
  const overlayProps = useMemo(
    () => ({ model: laidOutModel ?? EMPTY_GRAPH_MODEL, selectedId, onSelect }),
    [laidOutModel, selectedId, onSelect],
  );
  const { runners, visuals, toolbarNodes, inspectorNodes } = useDiagramOverlays(overlayProps);
  const hasOverlayToolbar = toolbarNodes.length > 0;

  // ── Render ───────────────────────────────────────────────────────────
  if (loading) return <LoadingState message="Loading trace map..." />;
  if (error)
    return (
      <ErrorBanner
        message={error}
        hint="Make sure the MCP server is running: spec-editor mcp --transport http"
      />
    );
  if (!fullModel || !laidOutModel) return <LoadingState message="Building graph..." />;

  return (
    <div className={`trace-map-view ${className || ""}`} data-testid="view-trace" data-spec-id="SCR-009">
      {/* Invisible — mounts one hook-runner per registered overlay so its
          `useDiagramOverlay` hook always runs, even before its `toolbar`/
          `inspector` output (if any) is placed below. */}
      {runners}
      <GraphToolbar
        availableAspects={availableAspects}
        selectedAspects={selectedAspects}
        onToggleAspect={toggleAspect}
        availableRelTypes={availableRelTypes}
        selectedRelTypes={selectedRelTypes}
        onToggleRelType={toggleRelType}
        search={search}
        onSearchChange={setSearch}
        onlyUnhealthy={onlyUnhealthy}
        onToggleOnlyUnhealthy={() => setOnlyUnhealthy((v) => !v)}
        onlyHoles={onlyHoles}
        onToggleOnlyHoles={() => setOnlyHoles((v) => !v)}
        hasSelection={!!selectedId}
        neighborhoodDepth={neighborhoodDepth}
        onNeighborhoodDepthChange={setNeighborhoodDepth}
        onFit={handleFit}
        nodeCount={laidOutModel.nodes.length}
        edgeCount={laidOutModel.edges.length}
      />
      {hasOverlayToolbar && (
        <div className="trace-map-overlays-toolbar">
          {toolbarNodes.map(({ id, node }) => (
            <div key={id} className="trace-map-overlay-group">
              {node}
            </div>
          ))}
        </div>
      )}
      <div className="trace-map-body">
        <div className="trace-map-canvas">
          <GraphCanvas
            model={laidOutModel}
            positions={positions}
            selectedId={selectedId}
            onSelect={onSelect}
            onOpen={onSelect}
            onInit={handleInit}
            overlays={visuals}
          />
        </div>
        <div className="trace-map-inspector">
          {inspectorNodes.map(({ id, node }) => (
            <div key={id} className="panel-padded trace-map-inspector-delta">
              {node}
            </div>
          ))}
          <GraphInspector model={laidOutModel} selectedId={selectedId} onNavigate={onSelect} />
        </div>
      </div>
    </div>
  );
}
