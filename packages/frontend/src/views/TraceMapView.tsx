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
 * Phase 11.3a (modular shell + plugin UI package): the Swarm/Changes and
 * other overlays this view used to compute and render directly are all
 * in a plugin (runtime activity plus other plugin-only capabilities). This file now
 * has zero imports from any plugin — it renders whatever `DiagramOverlay`s
 * are registered via `shell/registry.ts`'s `registerDiagramOverlay`
 * (Trace Map's own overlay toolbar row + inspector-column extras come
 * from THEIR `toolbar`/`inspector` output, not from markup here) through
 * `shell/diagramOverlays.tsx`'s `useDiagramOverlays`. With no plugin bundle
 * loaded, `useDiagramOverlays` simply returns nothing to render — the
 * overlay toolbar row is omitted entirely (see the `hasOverlays` check
 * below), and the map behaves exactly like the pre-11.3a "no overlay
 * toggled on" state.
 *
 * @implements REQ-178 — this old view is NOT reachable from Design × Graph
 * (that cell opens the embedded Atlas, `view=trace`/`view=atlas`); it stays
 * registered only for Run × image (via `RunImageView`) until Atlas run views
 * exist.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ReactFlowInstance } from "@xyflow/react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList, reloadElementList } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { ViewLegend } from "@/components/ViewLegend";
import { GraphCanvas, type FlowNode, type FlowEdge } from "@/components/graph/GraphCanvas";
import { GraphToolbar } from "@/components/graph/GraphToolbar";
import { GraphInspector } from "@/components/graph/GraphInspector";
import { TraceMapBudgetBar } from "./TraceMapBudgetBar";
import { AspectOverview } from "./AspectOverview";
import { AspectTreemap } from "./AspectTreemap";
import { isTraceElement as isInScope, TRACE_REL_TYPES } from "./traceScope";
import { buildGraph } from "@/graph/model";
import { computeHealth, applyHealth, REQUIREMENT_ASPECTS } from "@/graph/health";
import { applyFilters } from "@/graph/filters";
import { readSharedFilters, writeSharedFilters } from "./traceSharedFilters";
import { applyStartBudget, type TraceMapScope } from "@/graph/startBudget";
import { traceMapLegendKeys } from "@/graph/legendKeys";
import { layeredLayout, type Point } from "@/graph/layout";
import type { ElementSummary, GraphModel } from "@/graph/types";
import { TRACE_MAP_BUDGET, uiText } from "@/config/uiPresentation";
import { useDiagramOverlays } from "@/shell/diagramOverlays";
import { useGraphProfiles } from "@/shell/registry";
import { GraphProfileCanvas, GraphProfileSwitch } from "./GraphProfileView";
import { hasRunSign, ALL_RUN_SIGNS, type RunFacts, type RunSign } from "./runFacts";

export interface TraceMapViewProps {
  selectedId: string | null;
  onSelect: (id: string) => void;
  className?: string;
  /** Run-time facts of the observation window; null while its journal pages load. */
  runFacts?: RunFacts | null;
  runSigns?: ReadonlySet<RunSign>;
}

const DEFAULT_ASPECTS = new Set<string>([
  ...REQUIREMENT_ASPECTS,
  "implementation",
  "sources",
]);
const COVERED_STATUSES = new Set(["reviewed", "tested", "confirmed"]);

const EMPTY_GRAPH_MODEL: GraphModel = { nodes: [], edges: [], dangling: [] };

// @implements SCR-009
export function TraceMapView({ selectedId, onSelect, className, runFacts, runSigns = ALL_RUN_SIGNS }: TraceMapViewProps) {
  const mcp = useMcp();

  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedAspects, setSelectedAspects] = useState<Set<string>>(DEFAULT_ASPECTS);
  // WID-116: relation type and uncovered-only are shared with the Trace report.
  const [selectedRelTypes, setSelectedRelTypes] = useState<Set<string>>(() => {
    const shared = readSharedFilters().relType;
    return new Set(shared ? [shared] : TRACE_REL_TYPES);
  });
  const [search, setSearch] = useState("");
  const [onlyUnhealthy, setOnlyUnhealthy] = useState(false);
  const [onlyUncovered, setOnlyUncovered] = useState(() => readSharedFilters().onlyUncovered === true);
  const [neighborhoodDepth, setNeighborhoodDepth] = useState<number | null>(null);
  // WID-077: rung of the start-budget ladder the map is showing. Always back
  // to "start" when the selection changes — a new selection means a new
  // neighbourhood to open on, not the previous element's widened scope.
  const [scope, setScope] = useState<TraceMapScope>("start");
  useEffect(() => {
    setScope("start");
  }, [selectedId]);

  const [positions, setPositions] = useState<Map<string, Point>>(new Map());
  const [laidOutModel, setLaidOutModel] = useState<GraphModel | null>(null);

  // Bumped by the retry button so a failed/timed-out load runs again without
  // a page reload (CON-020).
  const [reloadNonce, setReloadNonce] = useState(0);
  const retry = useCallback(() => setReloadNonce((n) => n + 1), []);

  const reactFlowRef = useRef<ReactFlowInstance<FlowNode, FlowEdge> | null>(null);

  // ── Load data ────────────────────────────────────────────────────────
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        // REQ-038: share this page load's single element-list fetch. The
        // retry button (`reloadNonce`) deliberately bypasses the shared
        // result — it exists to redo a load the user saw fail or stall.
        const result =
          reloadNonce === 0
            ? await fetchElementList<{ elements: ElementSummary[] }>(mcp)
            : await reloadElementList<{ elements: ElementSummary[] }>(mcp);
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
  }, [mcp, reloadNonce]);

  // ── Build + score health (pure, cheap even for large projects) ─────────
  const fullModel = useMemo<GraphModel | null>(() => {
    if (!elements) return null;
    const scoped = elements.filter(isInScope);
    const built = buildGraph(scoped);
    const health = computeHealth(built);
    const healthy = applyHealth(built, health);
    if (!runFacts) return healthy;
    // Run × image: a node with no confirmation sign in the window is a hole.
    return {
      ...healthy,
      nodes: healthy.nodes.map((n) =>
        n.health === "ok" && !hasRunSign(runFacts.get(n.id), runSigns) ? { ...n, health: "hole" as const } : n,
      ),
    };
  }, [elements, runFacts, runSigns]);

  const availableAspects = useMemo(() => {
    if (!fullModel) return [] as string[];
    return [...new Set(fullModel.nodes.map((n) => n.aspect))].sort();
  }, [fullModel]);

  const availableRelTypes = useMemo(() => {
    if (!fullModel) return [] as string[];
    return [...new Set(fullModel.edges.map((e) => e.relType))].sort();
  }, [fullModel]);

  // CON-125: the coverage report's definition (CoverageReport.tsx): an element
  // whose status is not reviewed/confirmed. Not derived from graph health.
  const uncoveredIds = useMemo(
    () =>
      new Set(
        (fullModel?.nodes ?? [])
          .filter((n) => !COVERED_STATUSES.has(n.status || ""))
          .map((n) => n.id),
      ),
    [fullModel],
  );

  // ── Apply interactive filters ────────────────────────────────────────
  const filteredModel = useMemo<GraphModel | null>(() => {
    if (!fullModel) return null;
    return applyFilters(fullModel, {
      aspects: selectedAspects,
      relTypes: selectedRelTypes,
      search,
      onlyUnhealthy,
      onlyUncovered: onlyUncovered ? uncoveredIds : undefined,
      neighborhoodOf:
        selectedId && neighborhoodDepth != null
          ? { id: selectedId, depth: neighborhoodDepth }
          : undefined,
    });
  }, [fullModel, selectedAspects, selectedRelTypes, search, onlyUnhealthy, onlyUncovered, uncoveredIds, selectedId, neighborhoodDepth]);

  // ── Narrow to the start budget (WID-077) ─────────────────────────────
  // Applied after the filters, so the counter's "total" is the graph the
  // current filters describe and every rung of the ladder is recomputed from
  // it — which is what makes expansion reversible.
  const budgetedModel = useMemo<GraphModel | null>(() => {
    if (!filteredModel) return null;
    return applyStartBudget(filteredModel, { scope, selectedId });
  }, [filteredModel, scope, selectedId]);

  // ── Layout (async; dagre runs on the main thread) ───────────────────
  useEffect(() => {
    if (!budgetedModel) return;
    let cancelled = false;
    layeredLayout.layout(budgetedModel).then((pos) => {
      if (cancelled) return;
      setPositions(pos);
      setLaidOutModel(budgetedModel);
    });
    return () => {
      cancelled = true;
    };
  }, [budgetedModel]);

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
      // WID-116: a single selected relation type is the report's relation filter.
      writeSharedFilters({ relType: next.size === 1 ? [...next][0] : undefined });
      return next;
    });
  }, []);

  const handleFit = useCallback(() => {
    // WID-077: the same readable lower bound as the fit on open — fitting
    // never zooms out past the point where node labels start to overlap.
    reactFlowRef.current?.fitView({
      padding: 0.2,
      duration: 200,
      minZoom: TRACE_MAP_BUDGET.minFitZoom,
    });
  }, []);

  const handleInit = useCallback((instance: ReactFlowInstance<FlowNode, FlowEdge>) => {
    reactFlowRef.current = instance;
  }, []);

  // ── Diagram overlays (Trace map's Swarm/Changes and other overlays, all
  // plugin-provided — see this module's own doc comment). `overlayProps` is memoized so
  // every registered overlay's own hook only re-runs when the graph model
  // or selection actually changes, not on every TraceMapView render. ────
  const overlayProps = useMemo(
    () => ({ model: laidOutModel ?? EMPTY_GRAPH_MODEL, selectedId, onSelect }),
    [laidOutModel, selectedId, onSelect],
  );
  const { runners, visuals, toolbarNodes, inspectorNodes } = useDiagramOverlays(overlayProps);
  const hasOverlayToolbar = toolbarNodes.length > 0;

  // REQ-056: the legend's contents follow the model on screen, not the full
  // graph — recomputed whenever filters or the start budget change it.
  const legendKeys = useMemo(
    () => (laidOutModel ? traceMapLegendKeys(laidOutModel) : new Set<string>()),
    [laidOutModel],
  );

  // ── Graph profiles (COM-1094): the switch is offered once a profile is
  // registered; picking one replaces the map with that profile's canvas. ──
  const graphProfiles = useGraphProfiles();
  const [activeProfileId, setActiveProfileId] = useState<string | null>(null);
  const activeProfile = graphProfiles.find((p) => p.id === activeProfileId) ?? null;
  const profileSwitch =
    graphProfiles.length > 0 ? (
      <GraphProfileSwitch profiles={graphProfiles} activeId={activeProfile?.id ?? null} onChange={setActiveProfileId} />
    ) : null;

  // ── Render ───────────────────────────────────────────────────────────
  // SCR-009: every state (loading, error, content) has a data-spec-id root.
  const stateRoot = (child: React.ReactNode) => (
    <div className={`trace-map-view ${className || ""}`} data-testid="view-trace" data-spec-id="SCR-009">
      {child}
    </div>
  );
  if (loading)
    return stateRoot(
      <LoadingState
        message={uiText("traceMapLoading")}
        source={uiText("sourceElementList")}
        onRetry={retry}
      />,
    );
  if (error)
    return stateRoot(<ErrorBanner message={error} hint={uiText("traceMapMcpHint")} onRetry={retry} />);
  if (!fullModel || !laidOutModel)
    return stateRoot(
      <LoadingState
        message={uiText("traceMapBuilding")}
        source={uiText("traceMapSourceLayout")}
        onRetry={retry}
      />,
    );

  if (elements && activeProfile) {
    return (
      <div className={`trace-map-view ${className || ""}`} data-testid="view-trace" data-spec-id="SCR-009">
        {profileSwitch}
        <div className="trace-map-body">
          <div className="trace-map-canvas">
            <GraphProfileCanvas
              profile={activeProfile}
              elements={elements}
              selectedId={selectedId}
              onSelect={onSelect}
            />
          </div>
        </div>
      </div>
    );
  }

  // WID-081: an aspect selection (the id is an aspect name, not an element)
  // or no selection shows the top-level aspect overview, not the element graph.
  const aspectSelected =
    !!selectedId && !elements?.some((e) => e.id === selectedId) && availableAspects.includes(selectedId);
  if (elements && (!selectedId || aspectSelected)) {
    return (
      <div className={`trace-map-view ${className || ""}`} data-testid="view-trace" data-spec-id="SCR-009">
        {profileSwitch}
        <AspectOverview
          elements={elements.filter(isInScope)}
          model={fullModel}
          aspect={aspectSelected ? selectedId : null}
          onSelect={onSelect}
        />
        <AspectTreemap
          elements={elements.filter(isInScope)}
          model={fullModel}
          aspect={aspectSelected ? selectedId : null}
        />
      </div>
    );
  }

  return (
    <div className={`trace-map-view ${className || ""}`} data-testid="view-trace" data-spec-id="SCR-009">
      {/* Invisible — mounts one hook-runner per registered overlay so its
          `useDiagramOverlay` hook always runs, even before its `toolbar`/
          `inspector` output (if any) is placed below. */}
      {runners}
      {profileSwitch}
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
        onlyUncovered={onlyUncovered}
        uncoveredCount={uncoveredIds.size}
        onToggleOnlyUncovered={() => {
          writeSharedFilters({ onlyUncovered: !onlyUncovered || undefined });
          setOnlyUncovered((v) => !v);
        }}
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
      <TraceMapBudgetBar
        scope={scope}
        hasSelection={!!selectedId}
        shown={laidOutModel.nodes.length}
        total={filteredModel?.nodes.length ?? laidOutModel.nodes.length}
        onScopeChange={setScope}
      />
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
            fitMinZoom={TRACE_MAP_BUDGET.minFitZoom}
          />
          {/* REQ-056: inside the canvas area, always visible, recomputed from
              the nodes/edges actually rendered — so a filter change or an
              expansion step changes the legend with it. */}
          <ViewLegend view="traceMap" activeKeys={legendKeys} className="view-legend--canvas" />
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
