"use client";

/**
 * GraphCanvas — React Flow wrapper used by every graph view (Trace Map today,
 * more views later). Pure presentation: it takes an already-filtered
 * `GraphModel` plus pre-computed `positions` (from a `LayoutEngine`) and
 * renders nodes/edges, selection, minimap and controls. No MCP calls here.
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type MouseEvent as ReactMouseEvent,
} from "react";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  getSmoothStepPath,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type ReactFlowInstance,
} from "@xyflow/react";
// NOTE: React Flow's stylesheet is imported once in `src/pages/_app.tsx` —
// Next.js's Pages Router only allows global (non-module) CSS imports from
// the custom App component, not from arbitrary components.

import type { GraphEdgeData, GraphModel, GraphNodeData, HealthStatus } from "@/graph/types";
import type { OverlayVisual } from "@/shell/types";
import { colors, font } from "@/styles/theme";
import { STATUS_COLORS } from "@/styles/theme";

export type FlowNodeData = GraphNodeData & Record<string, unknown>;
export type FlowEdgeData = GraphEdgeData & Record<string, unknown>;
export type FlowNode = Node<FlowNodeData, "specNode">;
export type FlowEdge = Edge<FlowEdgeData, "specEdge">;

function truncate(s: string, max: number): string {
  return s.length <= max ? s : s.slice(0, max - 1) + "…";
}

/** Left-border color per health state (see GraphInspector for the legend). */
const HEALTH_BORDER: Record<HealthStatus, string> = {
  ok: colors.border.default,
  violated: colors.accent.error,
  affected: colors.accent.warning,
  hole: colors.text.muted,
  bug: colors.accent.error,
  deprecated: colors.text.dim,
};

// ── Custom node ───────────────────────────────────────────────────────────

function GraphNodeCard({ data, selected }: NodeProps<FlowNode>) {
  const borderColor = HEALTH_BORDER[data.health] ?? colors.border.default;
  const isHole = data.health === "hole";
  const isBug = data.health === "bug";
  const isDeprecated = data.health === "deprecated";
  // Diagram overlay (Trace map's Swarm/Changes/Breakpoints, all Pro —
  // `shell/diagramOverlays.tsx`) — a single merged `OverlayVisual` per
  // node, injected into `data` by `GraphCanvas`'s `overlays` prop. This
  // component has no notion of what a "swarm" or "change" is; it only
  // knows how to paint a ring/badge/label from the generic shape.
  const overlay = (data as { overlay?: OverlayVisual }).overlay;
  const ringColor = overlay?.ringColor;
  const ringDashed = !!overlay?.ringDashed;

  return (
    <div
      className={`graph-node-card${selected ? " graph-node-card--selected" : ""}${
        overlay ? " graph-node-card--overlay" : ""
      }${
        // Fix (view-registration race acceptance, 2026-09-20): reflect
        // back WHICH overlay decorated this node as its own
        // `graph-node-card--{sourceId}` marker (`.graph-node-card--
        // changes`/`--swarm`/`--breakpoints`, still just "unstyled
        // markers" per `globals.css`) — a plain string interpolation, no
        // built-in knowledge here of what any overlay id means.
        overlay?.sourceId ? ` graph-node-card--${overlay.sourceId}` : ""
      }`}
      style={{
        borderLeftColor: borderColor,
        borderLeftStyle: isHole ? "dashed" : "solid",
        background: isBug ? "rgba(244, 67, 54, 0.12)" : colors.bg.panel,
        opacity: isDeprecated ? 0.55 : 1,
        boxShadow: ringColor && !ringDashed ? `0 0 0 2px ${ringColor}` : undefined,
        outline: ringColor && ringDashed ? `2px dashed ${ringColor}` : undefined,
        outlineOffset: ringDashed ? 1 : undefined,
      }}
      title={`${data.id} — ${data.title}\nhealth: ${data.health}${
        overlay?.label ? `\n${overlay.label}` : ""
      }${overlay?.badgeTip ? `\n${overlay.badgeTip}` : ""}`}
    >
      <Handle type="target" position={Position.Left} style={{ opacity: 0 }} />
      {overlay?.badge ? (
        <span className="graph-node-card__bp-badge" title={overlay.badgeTip}>
          {overlay.badge}
        </span>
      ) : null}
      <div className="graph-node-card__top">
        <span
          className="graph-node-card__dot"
          style={{ background: STATUS_COLORS[data.status] || STATUS_COLORS.draft }}
        />
        <span className="graph-node-card__id">{data.id}</span>
      </div>
      <div className="graph-node-card__title">{truncate(data.title, 40)}</div>
      <div className="graph-node-card__aspect">{data.aspect.replace(/_/g, " ")}</div>
      {overlay?.label && (
        <div className="graph-node-card__swarm-label" style={{ color: ringColor }}>
          {overlay.label}
        </div>
      )}
      <Handle type="source" position={Position.Right} style={{ opacity: 0 }} />
    </div>
  );
}

// ── Custom edge ───────────────────────────────────────────────────────────

interface EdgeVisual {
  stroke: string;
  dashed: boolean;
  width: number;
}

/** Muted warning color for "suspected" incident links — dimmer than the
 * solid `colors.accent.warning` used for the "affected" health state, so a
 * suspected edge reads as tentative rather than as an active alert. */
const SUSPECTED_STROKE = "rgba(255, 167, 38, 0.65)";

function edgeVisualFor(relType: string, suspected?: boolean): EdgeVisual {
  if (suspected) {
    return { stroke: SUSPECTED_STROKE, dashed: true, width: 1.5 };
  }
  if (relType === "violates") {
    return { stroke: colors.accent.error, dashed: false, width: 2 };
  }
  if (relType === "implements" || relType === "tested_by") {
    return { stroke: colors.accent.primary, dashed: false, width: 1.5 };
  }
  if (relType === "parent") {
    return { stroke: colors.text.dim, dashed: true, width: 1 };
  }
  return { stroke: colors.text.muted, dashed: true, width: 1 };
}

function GraphEdgeLine({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  markerEnd,
}: EdgeProps<FlowEdge>) {
  const [edgePath] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 8,
  });
  const relType = data?.relType ?? "";
  const { stroke, dashed, width } = edgeVisualFor(relType, data?.suspected);
  const tooltipBase = data?.role ? `${relType} (${data.role})` : relType;
  const tooltip = data?.suspected ? `${tooltipBase} — suspected` : tooltipBase;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          stroke,
          strokeWidth: width,
          strokeDasharray: dashed ? "4 3" : undefined,
        }}
      />
      {/* Wider, invisible hit-path so hovering anywhere near the line shows
          a native tooltip with the relationship type — the CSP here forbids
          any JS tooltip library, so we lean on the browser's own <title>. */}
      <path
        d={edgePath}
        fill="none"
        stroke="transparent"
        strokeWidth={14}
        style={{ pointerEvents: "stroke" }}
      >
        <title>{tooltip}</title>
      </path>
    </>
  );
}

const edgeTypes = { specEdge: GraphEdgeLine };

/** A custom node-card component, used in place of the default trace-map
 * `GraphNodeCard` — see `GraphCanvasProps.nodeRenderer`. */
export type NodeRenderer = (props: NodeProps<FlowNode>) => ReturnType<typeof GraphNodeCard>;

// ── Canvas ────────────────────────────────────────────────────────────────

export interface GraphCanvasProps {
  model: GraphModel;
  positions: Map<string, { x: number; y: number }>;
  selectedId?: string | null;
  onSelect?: (id: string) => void;
  onOpen?: (id: string) => void;
  onInit?: (instance: ReactFlowInstance<FlowNode, FlowEdge>) => void;
  className?: string;
  /**
   * Swap in a custom node-card component in place of the default
   * trace-map `GraphNodeCard` — used by the Agents/Runs/Pipeline-plan
   * views, whose node cards show agent/run/task-specific fields that
   * don't fit the trace-map's `GraphNodeData` card. Falls back to the
   * default card when omitted, so every existing caller is unaffected.
   */
  nodeRenderer?: NodeRenderer;
  /**
   * Diagram overlay markers (Trace map's Swarm/Changes/Breakpoints, all
   * Pro — computed and merged by `shell/diagramOverlays.tsx`'s
   * `useDiagramOverlays`), one generic `OverlayVisual` per element,
   * merged into each matching node's `data.overlay` so `GraphNodeCard`
   * can render a ring/badge/label. Optional — omitted, this renders
   * exactly as a plain trace map with no overlay.
   */
  overlays?: Map<string, OverlayVisual>;
  /**
   * Hide the minimap — useful for a small graph embedded in a narrow
   * panel (e.g. the Pipeline plan graph), where the minimap has little
   * value and can visually collide with the last node(s). Defaults to
   * showing it (existing behavior).
   */
  hideMinimap?: boolean;
  /**
   * Re-fit the view (`ReactFlowInstance.fitView()`) whenever this value
   * changes, in addition to the one-time fit React Flow's own `fitView`
   * prop performs on mount. Needed anywhere the *same* mounted canvas can
   * end up showing a different tree/layout, or a different container size,
   * without remounting — e.g. RunsView's compare-mode panes, where picking
   * a different run to compare swaps the model/positions in place, and the
   * sibling pane appearing/disappearing changes this pane's own width
   * after its initial fit already ran. Omit it for canvases that always
   * remount when their content changes (the mount-time fit alone is
   * enough there).
   */
  fitKey?: string | number;
}

function GraphCanvasInner({
  model,
  positions,
  selectedId,
  onSelect,
  onOpen,
  onInit,
  hideMinimap,
  className,
  nodeRenderer,
  overlays,
  fitKey,
}: GraphCanvasProps) {
  const nodeTypes = useMemo(
    () => ({ specNode: nodeRenderer ?? GraphNodeCard }),
    [nodeRenderer],
  );

  // Track the live instance (via `onInit`, which React Flow calls once it's
  // ready) so the `fitKey` effect below can re-fit on demand — independent
  // of the `fitView` prop passed to `<ReactFlow>`, which only ever fits once,
  // on that component's own mount.
  const rfInstanceRef = useRef<ReactFlowInstance<FlowNode, FlowEdge> | null>(null);
  const handleInit = useCallback(
    (instance: ReactFlowInstance<FlowNode, FlowEdge>) => {
      rfInstanceRef.current = instance;
      onInit?.(instance);
    },
    [onInit],
  );

  const computedNodes = useMemo<FlowNode[]>(
    () =>
      model.nodes.map((n) => {
        const pos = positions.get(n.id) ?? { x: 0, y: 0 };
        const overlayVisual = overlays?.get(n.id);
        return {
          id: n.id,
          type: "specNode",
          position: pos,
          data: {
            ...n,
            ...(overlayVisual ? { overlay: overlayVisual } : {}),
          },
        };
      }),
    [model, positions, overlays],
  );

  const computedEdges = useMemo<FlowEdge[]>(
    () =>
      model.edges.map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        type: "specEdge",
        data: { relType: e.relType, role: e.role, suspected: e.suspected },
      })),
    [model],
  );

  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(computedNodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<FlowEdge>(computedEdges);

  // Re-sync whenever the upstream model/layout changes (new filters, new
  // MCP data, re-layout). Local drag positions are intentionally discarded
  // in that case — the layout engine is the source of truth for a fresh model.
  useEffect(() => {
    setNodes(computedNodes);
  }, [computedNodes, setNodes]);
  useEffect(() => {
    setEdges(computedEdges);
  }, [computedEdges, setEdges]);

  // Reflect selection onto the existing node array without recomputing layout.
  useEffect(() => {
    setNodes((current) =>
      current.map((n) => {
        const shouldSelect = n.id === selectedId;
        if (Boolean(n.selected) === shouldSelect) return n;
        return { ...n, selected: shouldSelect };
      }),
    );
  }, [selectedId, setNodes]);

  const handleNodeClick = useCallback(
    (_event: ReactMouseEvent, node: FlowNode) => {
      onSelect?.(node.id);
    },
    [onSelect],
  );
  const handleNodeDoubleClick = useCallback(
    (_event: ReactMouseEvent, node: FlowNode) => {
      onOpen?.(node.id);
    },
    [onOpen],
  );
  const minimapNodeColor = useCallback(
    (n: FlowNode) => HEALTH_BORDER[n.data.health] ?? colors.border.default,
    [],
  );

  // Re-fit whenever `fitKey` changes (and an instance already exists —
  // i.e. never on this canvas's own first mount, which the `fitView` prop
  // below already covers). Deferred one frame so a just-committed layout
  // change or sibling-pane resize has actually reflowed the DOM before
  // React Flow measures node/container sizes.
  useEffect(() => {
    if (fitKey === undefined) return;
    const instance = rfInstanceRef.current;
    if (!instance) return;
    const raf = requestAnimationFrame(() => {
      instance.fitView({ padding: 0.15 });
    });
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fitKey]);

  return (
    <div className={`graph-canvas ${className || ""}`}>
      <ReactFlow<FlowNode, FlowEdge>
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodeClick={handleNodeClick}
        onNodeDoubleClick={handleNodeDoubleClick}
        onInit={handleInit}
        colorMode="dark"
        fitView
        minZoom={0.05}
        maxZoom={2}
        proOptions={{ hideAttribution: true }}
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={24}
          size={1}
          color={colors.border.subtle}
          style={{ background: colors.bg.page }}
        />
        {!hideMinimap && (
          <MiniMap
            pannable
            zoomable
            nodeColor={minimapNodeColor}
            maskColor="rgba(15, 15, 26, 0.65)"
            style={{ background: colors.bg.panel }}
          />
        )}
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

/** Public entry point — wraps the inner canvas with its own React Flow provider. */
export function GraphCanvas(props: GraphCanvasProps) {
  return (
    <ReactFlowProvider>
      <GraphCanvasInner {...props} />
    </ReactFlowProvider>
  );
}

// Re-export for callers that want to size text consistently with the canvas.
export const GRAPH_NODE_FONT = font.sans;
