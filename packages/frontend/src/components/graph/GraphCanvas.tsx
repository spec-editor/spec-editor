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
  useState,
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
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useStore,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type NodeTypes,
  type OnConnectEnd,
  type OnNodeDrag,
  type ReactFlowInstance,
} from "@xyflow/react";
// NOTE: React Flow's stylesheet is imported once in `src/pages/_app.tsx` —
// Next.js's Pages Router only allows global (non-module) CSS imports from
// the custom App component, not from arbitrary components.

import type { GraphEdgeData, GraphModel, GraphNodeData, HealthStatus } from "@/graph/types";
import type { OverlayVisual } from "@/shell/types";
import { EntityNodeCard } from "./nodeCards/EntityNodeCard";
import { UmlNodeCard } from "./nodeCards/UmlNodeCard";
import { UmlEdge } from "./edges/UmlEdge";
import { LaneNodeCard } from "./nodeCards/LaneNodeCard";
import { getNodeRenderer } from "./nodeCards/registry";
import { colors, font } from "@/styles/theme";
import { STATUS_COLORS } from "@/styles/theme";
import { uiText } from "@/config/uiPresentation";
import { useThemeVersion } from "@/styles/themeChoice";

export type FlowNodeData = GraphNodeData & Record<string, unknown>;
export type FlowEdgeData = GraphEdgeData & Record<string, unknown>;
export type FlowNode = Node<FlowNodeData, "specNode" | "laneNode" | "entityNode">;

/** Edge labels are hidden below this zoom (COM-1108). */
export const EDGE_LABEL_MIN_ZOOM = 0.4;
export type FlowEdge = Edge<FlowEdgeData, "specEdge" | "umlEdge">;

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

/** @implements COM-1106 — the badge of a step with more than one outgoing flow edge. */
function GatewayBadge() {
  return (
    <span
      data-spec-id="CON-181"
      data-testid="graph-gateway-badge"
      className="graph-node-card__gateway"
      title={uiText("graphGatewayTip")}
    >
      ◇
    </span>
  );
}

/** @implements COM-1106 — the badge of a step with more than one incoming flow edge. */
function MergeBadge() {
  return (
    <span
      data-spec-id="CON-181"
      data-testid="graph-merge-badge"
      className="graph-node-card__merge"
      title={uiText("graphMergeTip")}
    >
      ◆
    </span>
  );
}

function GraphNodeCard({ data, selected, isConnectable }: NodeProps<FlowNode>) {
  const borderColor = HEALTH_BORDER[data.health] ?? colors.border.default;
  const isHole = data.health === "hole";
  const isBug = data.health === "bug";
  const isDeprecated = data.health === "deprecated";
  // Diagram overlay (Trace map's Swarm/Changes/Breakpoints, all the plugin —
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
      <Handle type="target" position={Position.Left} isConnectable={isConnectable} style={{ opacity: isConnectable ? 1 : 0 }} />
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
        {data.gateway ? <GatewayBadge /> : null}
        {data.merge ? <MergeBadge /> : null}
      </div>
      <div className="graph-node-card__title">{truncate(data.title, 40)}</div>
      <div className="graph-node-card__aspect">{data.aspect.replace(/_/g, " ")}</div>
      {overlay?.label && (
        <div className="graph-node-card__swarm-label" style={{ color: ringColor }}>
          {overlay.label}
        </div>
      )}
      <Handle type="source" position={Position.Right} isConnectable={isConnectable} style={{ opacity: isConnectable ? 1 : 0 }} />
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

/** @implements REQ-217 -- a violates link is red while its defect is open, amber once fix_verified. */
export function edgeVisualFor(relType: string, suspected?: boolean, state?: string): EdgeVisual {
  if (suspected) {
    return { stroke: SUSPECTED_STROKE, dashed: true, width: 1.5 };
  }
  if (relType === "violates") {
    return {
      stroke: state === "fix_verified" ? colors.accent.warning : colors.accent.error,
      dashed: false,
      width: 2,
    };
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
  const { stroke, dashed, width } = edgeVisualFor(relType, data?.suspected, data?.state);
  const tooltipBase = data?.role ? `${relType} (${data.role})` : relType;
  const zoom = useStore((st) => st.transform[2]);
  const label = data?.role;
  const tooltip = data?.suspected
    ? `${tooltipBase} — suspected`
    : data?.state === "fix_verified"
      ? `${tooltipBase} — fix verified`
      : tooltipBase;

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
      {label && zoom >= EDGE_LABEL_MIN_ZOOM ? (
        <text
          data-testid="graph-edge-label"
          x={(sourceX + targetX) / 2}
          y={(sourceY + targetY) / 2 - 4}
          textAnchor="middle"
          fontSize={10}
          fill={colors.text.muted}
        >
          {label}
        </text>
      ) : null}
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

const edgeTypes = { specEdge: GraphEdgeLine, umlEdge: UmlEdge };

/** A custom node-card component, used in place of the default trace-map
 * `GraphNodeCard` — see `GraphCanvasProps.nodeRenderer`. */
export type NodeRenderer = (props: NodeProps<FlowNode>) => ReturnType<typeof GraphNodeCard>;

/**
 * Opt-in editing handlers for `GraphCanvas`.
 *
 * @implements COM-1099 — enable_canvas_editing(edit)
 */
export interface GraphEditHandlers {
  onConnect: (connection: Connection) => void;
  isValidConnection: (connection: Connection | Edge) => boolean;
  onNodeDragStop: OnNodeDrag<FlowNode>;
  onNodesDelete: (nodes: FlowNode[]) => void;
  onRename: (id: string, title: string) => void;
  /** Deleting selected edges disconnects them. */
  onEdgesDelete?: (edges: FlowEdge[]) => void;
}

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
   * plugin-provided — computed and merged by `shell/diagramOverlays.tsx`'s
   * `useDiagramOverlays`), one generic `OverlayVisual` per element,
   * merged into each matching node's `data.overlay` so `GraphNodeCard`
   * can render a ring/badge/label. Optional — omitted, this renders
   * exactly as a plain trace map with no overlay.
   */
  overlays?: Map<string, OverlayVisual>;
  /**
   * Key of a node renderer in the renderer registry (`nodeCards/registry`),
   * normally a profile's `nodeRenderer`; used for default nodes when no
   * explicit `nodeRenderer` is given.
   */
  rendererKey?: string;
  /** class/er profile notation: nodes are drawn by `UmlNodeCard` (COM-1223). */
  notation?: "uml-class" | "er-crowsfoot";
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
  /**
   * Lower bound for the zoom the mount-time (and `fitKey`) fit may settle on.
   *
   * @implements WID-077 — the start budget is only readable if the default
   * zoom keeps node labels from overlapping, and labels start colliding once
   * a fit zooms far enough out. With this set, the fit stops at that zoom and
   * the view pans instead of shrinking the cards further. Omitted, fitting is
   * unbounded (existing behavior for graphs that are small by construction).
   */
  fitMinZoom?: number;
  /**
   * @implements COM-1099 — editing is opt-in: nodes are draggable and
   * connectable only when set. Omitted, the canvas is the same read-only
   * canvas as before (Trace Map and plugin views are unchanged).
   */
  edit?: GraphEditHandlers;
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
  rendererKey,
  notation,
  overlays,
  fitKey,
  fitMinZoom,
  edit,
}: GraphCanvasProps) {
  const nodeTypes = useMemo<NodeTypes>(
    () => ({
      specNode: (nodeRenderer ?? getNodeRenderer(rendererKey) ?? GraphNodeCard) as NodeTypes[string],
      laneNode: LaneNodeCard,
      entityNode: notation ? UmlNodeCard : EntityNodeCard,
    }),
    [nodeRenderer, rendererKey, notation],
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
          type: n.element_type === "lane" ? "laneNode" : n.rows || notation ? "entityNode" : "specNode",
          position: pos,
          // A lane header stands for the lane, not for an editable element.
          ...(n.element_type === "lane" ? { deletable: false, connectable: false } : {}),
          data: {
            ...n,
            ...(notation ? { notation } : {}),
            ...(overlayVisual ? { overlay: overlayVisual } : {}),
          },
        };
      }),
    [model, positions, overlays, notation],
  );

  const computedEdges = useMemo<FlowEdge[]>(
    () =>
      model.edges.map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        type: notation ? "umlEdge" : "specEdge",
        data: { relType: e.relType, role: e.role, suspected: e.suspected, state: e.state, ...(notation ? { notation } : {}) },
      })),
    [model, notation],
  );

  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(computedNodes);
  const flow = useReactFlow();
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

  // @implements REQ-129 -- a colour theme switch re-renders every node card
  // from the new CSS variable values, in place: positions and viewport stay.
  const themeVersion = useThemeVersion();
  useEffect(() => {
    if (themeVersion === 0) return;
    setNodes((current) => current.map((n) => ({ ...n, data: { ...n.data, themeVersion } })));
  }, [themeVersion, setNodes]);
  const colorMode = useMemo<"light" | "dark" | "system">(() => {
    const t = typeof document === "undefined" ? null : document.documentElement.getAttribute("data-theme");
    return t === "light" || t === "dark" ? t : "system";
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [themeVersion]);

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

  // Centre the canvas on the selected node (tree click or node click).
  // @implements COM-1302 — centre at the current zoom (setCenter); a node outside
  // the visible area is fitted by id, never zooming in beyond the current zoom.
  useEffect(() => {
    if (!selectedId) return;
    const node = flow.getNode(selectedId);
    if (!node) return;
    const { x, y, zoom } = flow.getViewport();
    const w = node.measured?.width ?? node.width ?? 0;
    const h = node.measured?.height ?? node.height ?? 0;
    const pane = document.querySelector(".graph-canvas")?.getBoundingClientRect();
    const left = node.position.x * zoom + x;
    const top = node.position.y * zoom + y;
    const visible =
      !pane ||
      (left >= 0 && top >= 0 && left + w * zoom <= pane.width && top + h * zoom <= pane.height);
    if (visible) {
      void flow.setCenter(node.position.x + w / 2, node.position.y + h / 2, { zoom, duration: 200 });
    } else {
      void flow.fitView({ nodes: [{ id: selectedId }], duration: 200, maxZoom: zoom });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, flow, nodes.length]);

  const handleNodeClick = useCallback(
    (_event: ReactMouseEvent, node: FlowNode) => {
      onSelect?.(node.id);
    },
    [onSelect],
  );
  // @implements COM-1099 -- with `edit`, a double click renames the node inline.
  const [renaming, setRenaming] = useState<{ id: string; title: string } | null>(null);
  const handleNodeDoubleClick = useCallback(
    (_event: ReactMouseEvent, node: FlowNode) => {
      if (edit) setRenaming({ id: node.id, title: node.data.title });
      else onOpen?.(node.id);
    },
    [onOpen, edit],
  );
  // Nothing is removed locally: the handlers decide (confirmation, write) and
  // the node or edge disappears with the model.
  const handleBeforeDelete = useCallback(
    async ({ nodes: doomedNodes, edges: doomedEdges }: { nodes: FlowNode[]; edges: FlowEdge[] }) => {
      if (doomedNodes.length > 0) edit?.onNodesDelete(doomedNodes);
      else if (doomedEdges.length > 0) edit?.onEdgesDelete?.(doomedEdges);
      return false;
    },
    [edit],
  );
  // @implements COM-1100 -- React Flow skips onConnect for a drop that
  // isValidConnection refused; hand it to onConnect so the Editor names the rule.
  const handleConnectEnd = useCallback<OnConnectEnd>(
    (_event, state) => {
      if (!edit || state.isValid !== false || !state.fromNode || !state.toNode) return;
      const fromTarget = state.fromHandle?.type === "target";
      const source = fromTarget ? state.toNode.id : state.fromNode.id;
      const target = fromTarget ? state.fromNode.id : state.toNode.id;
      if (source === target) return;
      edit.onConnect({ source, target, sourceHandle: null, targetHandle: null });
    },
    [edit],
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
      instance.fitView({ padding: 0.15, minZoom: fitMinZoom });
    });
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fitKey, fitMinZoom]);

  return (
    <div className={`graph-canvas ${className || ""}`} data-theme-version={themeVersion} data-spec-id="WID-145">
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
        nodesDraggable={!!edit}
        nodesConnectable={!!edit}
        onConnect={edit?.onConnect}
        isValidConnection={edit?.isValidConnection}
        onConnectEnd={edit ? handleConnectEnd : undefined}
        onNodeDragStop={edit?.onNodeDragStop}
        onBeforeDelete={edit ? handleBeforeDelete : undefined}
        deleteKeyCode={edit ? ["Backspace", "Delete"] : undefined}
        colorMode={colorMode}
        fitView
        fitViewOptions={fitMinZoom !== undefined ? { minZoom: fitMinZoom } : undefined}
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
        {edit && renaming ? (
          <Panel position="top-center">
            <input
              autoFocus
              className="graph-toolbar-search"
              data-testid="graph-rename-input"
              aria-label={`Rename ${renaming.id}`}
              value={renaming.title}
              onChange={(e) => setRenaming({ id: renaming.id, title: e.target.value })}
              onBlur={() => setRenaming(null)}
              onKeyDown={(e) => {
                e.stopPropagation();
                if (e.key === "Escape") setRenaming(null);
                if (e.key !== "Enter") return;
                const title = renaming.title.trim();
                if (title) edit.onRename(renaming.id, title);
                setRenaming(null);
              }}
            />
          </Panel>
        ) : null}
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
