"use client";

/**
 * GraphEditorView — the Editor view in Design × Graph: the graph profile of
 * the selected element's aspect on the shared `GraphCanvas`, editable when
 * the connected server offers `write_element`.
 *
 * @implements COM-1109 — the profile follows the type switch.
 * @implements COM-1221 — the type switch lists the catalog types; drill-down,
 * breadcrumb, history and the `?view=editor&scope=&type=` address across levels.
 * @implements COM-1223 — the profile of the chosen type is drawn on the canvas,
 * or as a chart in the same cell.
 * @implements COM-1224 — drill_into (↘, Enter, double click when read-only),
 * go_up, the breadcrumb and the scope and type kept in the address.
 * @implements COM-1099 — `edit` is passed to the canvas only when
 * `useControlVisibility("write_element")` is true; otherwise the view is
 * read-only: no connection handles, no palette and no node drag.
 * @implements COM-1102 — the «+» palette creates an element of a
 * `profile.create` type under the scoped element.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Connection, Edge, ReactFlowInstance } from "@xyflow/react";
import { ConfirmDialog } from "@/components/edit/ConfirmDialog";
import {
  GraphCanvas,
  type FlowEdge,
  type FlowNode,
  type GraphEditHandlers,
} from "@/components/graph/GraphCanvas";
import { GraphInspector } from "@/components/graph/GraphInspector";
import { TypeChart } from "@/components/graph/TypeChart";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { nextIdFor } from "@/edit/model";
import type { MethodologyAspect, MethodologyResult } from "@/edit/types";
import { allowedRelTypes, chooseConnectType } from "@/graph/connectRules";
import { computeLaneBands, defaultLayout, DEFAULT_NODE_HEIGHT, DEFAULT_NODE_WIDTH, type Point } from "@/graph/layout";
import { clearLayout, loadLayout, mergeLayout, saveNodePosition, type SavedLayout } from "@/graph/layoutStore";
import { listApplicableTypes, loadDiagramCatalog } from "@/graph/diagramCatalog";
import { selectDefaultType } from "@/graph/defaultType";
import { breadcrumb, drillDown, drillUp, levelAddress } from "@/graph/drillDown";
import { editorTypeProfiles, pluginTypeProfiles, typeIdOf, typePositions } from "@/graph/typeProfiles";
import { applyProfile, deriveProfiles, type GraphProfile } from "@/graph/profile";
import type { ElementSummary, GraphModel, GraphNodeData } from "@/graph/types";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList } from "@/mcp/elementList";
import { fetchMethodology } from "@/mcp/methodologyStore";
import { useControlVisibility } from "@/mcp/useControlVisibility";
import { useRegisteredGraphProfiles } from "@/shell/registry";
import type { GraphProfile as ShellGraphProfile, ViewComponentProps } from "@/shell/types";
import { useGraphEdits } from "./graphEditor/useGraphEdits";

const ROW_HEIGHT = 18;

function nodeSize(node: GraphNodeData) {
  return { width: DEFAULT_NODE_WIDTH, height: DEFAULT_NODE_HEIGHT + (node.rows?.length ?? 0) * ROW_HEIGHT };
}

/** The profile a methodology `visual.graph` hint declares for its aspect. */
function hintProfile(aspect: MethodologyAspect | undefined): GraphProfile | null {
  const hint = aspect?.visual?.graph;
  if (!aspect || !hint) return null;
  const nodes = hint.nodes ?? aspect.element_types.map((t) => t.name);
  return {
    id: aspect.name,
    aspect: aspect.name,
    nodes,
    edges: (hint.edges ?? []).map((e) => e.rel),
    layout: hint.layout ?? "layered",
    embed: hint.embed,
    flow: hint.flow,
    lanes: hint.lanes,
    maxLanes: hint.max_lanes,
    create: nodes,
  };
}

/** Every profile the Editor offers: a methodology hint per aspect, else the derived default. */
export function editorProfiles(elements: ElementSummary[], methodology: MethodologyResult | null): GraphProfile[] {
  const hinted = (methodology?.aspects ?? []).map(hintProfile).filter((p): p is GraphProfile => p !== null);
  const derived = deriveProfiles(elements)
    .filter((d) => !hinted.some((h) => h.aspect === d.aspect))
    .map((d) => ({ ...d, create: d.nodes }));
  return [...hinted, ...derived];
}

/**
 * @implements COM-1109 — select_profile: the profile of the diagram type
 * chosen in the type switch (`typeId`) for the current aspect. The aspect is
 * the one `selectedId` names or belongs to, else the first one with elements.
 */
export function selectProfile(
  profiles: GraphProfile[],
  elements: ElementSummary[],
  selectedId: string | null,
  typeId?: string | null,
  registered?: readonly ShellGraphProfile[],
): GraphProfile | null {
  const selected = elements.find((el) => el.id === selectedId);
  const aspect = selected?.aspect ?? selectedId;
  const base =
    profiles.find((p) => p.aspect === aspect) ??
    profiles.find((p) => elements.some((el) => el.aspect === p.aspect)) ??
    profiles[0] ??
    null;
  if (!base || !typeId) return base;
  // @implements COM-1223 — a plugin-added type is chosen like a catalog one.
  return editorTypeProfiles(base, registered).find((p) => p.id === `${base.aspect}:${typeId}`) ?? base;
}

/** localStorage key of the type chosen last in the type switch. */
const LAST_TYPE_KEY = "graph-editor-type";

const LANE_HEADER_GAP = 60;
/** Id of the header node of the «unassigned» band; no element has it. */
export const UNASSIGNED_LANE = "lane:unassigned";

/**
 * @implements COM-1109 — a profile with `lanes` draws one swim lane per first
 * target of that relationship: the lane of every node, and a `lane` header
 * node per lane (`laneNode` on the canvas).
 * @implements COM-1107 — a node linked to no participant goes to the
 * «unassigned» band, which has its own header node.
 */
export function laneModel(
  profile: GraphProfile,
  elements: ElementSummary[],
  model: GraphModel,
): { model: GraphModel; laneOf: Map<string, string> } {
  const laneOf = new Map<string, string>();
  if (!profile.lanes) return { model, laneOf };
  const byId = new Map(elements.map((el) => [el.id, el]));
  const headers = new Map<string, GraphNodeData>();
  for (const node of model.nodes) {
    const lane = byId.get(node.id)?.relationships?.[profile.lanes]?.[0]?.target;
    if (!lane || model.nodes.some((n) => n.id === lane)) continue;
    laneOf.set(node.id, lane);
    if (headers.has(lane)) continue;
    const target = byId.get(lane);
    headers.set(lane, {
      id: lane,
      title: target?.title ?? lane,
      aspect: target?.aspect ?? profile.aspect,
      element_type: "lane",
      status: target?.status ?? "",
      health: "ok",
      degree: 0,
    });
  }
  if (headers.size > 0 && model.nodes.some((n) => !laneOf.has(n.id))) {
    headers.set(UNASSIGNED_LANE, {
      id: UNASSIGNED_LANE,
      title: uiText("graphLaneUnassigned"),
      aspect: profile.aspect,
      element_type: "lane",
      status: "",
      health: "ok",
      degree: 0,
    });
  }
  return { model: { ...model, nodes: [...model.nodes, ...headers.values()] }, laneOf };
}

export function profileLabel(profile: GraphProfile): string {
  return `${profile.aspect.replace(/_/g, " ")} · ${profile.layout}`;
}

interface PaletteProps {
  types: string[];
  onPick: (type: string) => void;
}

/** @implements COM-1102 — the palette lists the element types of `profile.create`. */
function GraphPalette({ types, onPick }: PaletteProps) {
  return (
    <span data-spec-id="CON-192" data-testid="graph-palette" role="menu">
      {types.map((type) => (
        <button
          key={type}
          className="toolbar-btn"
          role="menuitem"
          draggable
          data-palette-type={type}
          onDragStart={(e) => e.dataTransfer.setData("application/x-graph-palette-type", type)}
          onClick={() => onPick(type)}
        >
          {type.replace(/_/g, " ")}
        </button>
      ))}
    </span>
  );
}

export function GraphEditorView({ selectedId, onSelect, setViewMode }: ViewComponentProps) {
  const mcp = useMcp();
  const canEdit = useControlVisibility("write_element") === true;

  const [elements, setElements] = useState<ElementSummary[] | null>(null);
  const [methodology, setMethodology] = useState<MethodologyResult | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const retry = useCallback(() => setReloadNonce((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setLoadError(null);
    Promise.all([fetchElementList<{ elements: ElementSummary[] }>(mcp), fetchMethodology(mcp)])
      .then(([list, meth]) => {
        if (cancelled) return;
        setElements(list.elements ?? []);
        setMethodology(meth);
      })
      .catch((e: unknown) => {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : "Failed to load elements");
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, reloadNonce]);

  const edits = useGraphEdits(mcp, elements, setElements);

  // ── Profile and scope follow the selection ───────────────────────────
  const profiles = useMemo(() => (elements ? editorProfiles(elements, methodology) : []), [elements, methodology]);
  // A profile picked in the switch holds until the selection changes.
  const [pickedProfileId, setPickedProfileId] = useState<string | null>(null);
  useEffect(() => {
    setPickedProfileId(null);
  }, [selectedId]);
  // ── Level: scope + type, kept in the address (?scope=&type=) and the history ──
  const [level, setLevel] = useState<{ scope: string | null; type: string | null }>(() => {
    if (typeof window === "undefined") return { scope: null, type: null };
    const q = new URLSearchParams(window.location.search);
    return { scope: q.get("scope"), type: q.get("type") };
  });
  const goLevel = useCallback((next: { scope: string | null; type: string | null }) => {
    setLevel(next);
    if (typeof window === "undefined") return;
    const url = new URL(window.location.href);
    for (const [k, v] of [["scope", next.scope], ["type", next.type]] as const) {
      if (v) url.searchParams.set(k, v);
      else url.searchParams.delete(k);
    }
    window.history.pushState(window.history.state, "", url);
  }, []);
  // Back/forward restore the level from the address.
  useEffect(() => {
    const onPop = () => {
      const q = new URLSearchParams(window.location.search);
      setLevel({ scope: q.get("scope"), type: q.get("type") });
      setPickedProfileId(null);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  // The aspect: the one picked in the aspect switch, else that of the scope or the selection.
  const aspectKey = profiles.find((p) => p.id === pickedProfileId)?.aspect ?? selectedId ?? level.scope;
  const baseProfile = useMemo(
    () => (elements ? selectProfile(profiles, elements, aspectKey) : null),
    [profiles, elements, aspectKey],
  );
  const [lastType, setLastType] = useState<string | null>(() =>
    typeof window === "undefined" ? null : window.localStorage.getItem(LAST_TYPE_KEY),
  );
  // @implements COM-1223 — register_type_profile: plugin-added types of the aspect, next to the catalog ones.
  const registered = useRegisteredGraphProfiles();
  const pluginTypes = useMemo(
    () => (baseProfile ? pluginTypeProfiles(baseProfile, registered) : []),
    [baseProfile, registered],
  );
  // The type: pinned in the address, else the default type rule of the aspect.
  const typeId = useMemo(() => {
    const known = [...loadDiagramCatalog().map((t) => t.id), ...pluginTypes.map(typeIdOf)];
    const aspect = methodology?.aspects.find((a) => a.name === baseProfile?.aspect);
    return selectDefaultType(aspect, known, { pinned: level.type, last: lastType });
  }, [methodology, baseProfile, pluginTypes, level.type, lastType]);
  const profile = useMemo(
    () => (elements ? selectProfile(profiles, elements, aspectKey, typeId, registered) : null),
    [profiles, elements, aspectKey, typeId, registered],
  );
  const crumbs = useMemo(() => (elements ? breadcrumb(elements, level.scope) : []), [elements, level.scope]);
  // A flow profile is scoped to one scenario: the selected element, or the
  // parent of the selected step. Any other profile is scoped to its aspect root.
  const scopeParent = useMemo(() => {
    if (level.scope) return level.scope;
    if (!profile?.flow) return null;
    const selected = elements?.find((el) => el.id === selectedId);
    if (!selected || selected.aspect !== profile.aspect) return null;
    return profile.nodes.includes(selected.element_type) ? selected.parent : selected.id;
  }, [profile, elements, selectedId, level.scope]);

  const laned = useMemo(() => {
    if (!elements || !profile) return null;
    return { ...laneModel(profile, elements, applyProfile(profile, elements, scopeParent)), profile, elements };
  }, [elements, profile, scopeParent]);
  const model = laned?.model ?? null;

  // @implements COM-1302 — a tree selection that is not on the canvas switches to its
  // aspect (aspectKey follows the selection) and to the scope containing it: its
  // container (the drill-down level), or the whole aspect for a scenario step.
  useEffect(() => {
    if (!elements || !model || !profile || !selectedId) return;
    const sel = elements.find((el) => el.id === selectedId);
    if (!sel || sel.aspect !== profile.aspect) return;
    const onCanvas = model.nodes.some((n) => n.id === sel.id || n.rows?.some((r) => r.id === sel.id));
    if (onCanvas) return;
    const scope = profile.flow ? null : sel.parent ?? null;
    if (scope !== level.scope) goLevel({ scope, type: level.type });
  }, [elements, model, profile, selectedId, level, goLevel]);

  const [laidOut, setLaidOut] = useState<{ model: GraphModel; positions: Map<string, Point> } | null>(null);
  useEffect(() => {
    if (!laned) return;
    const { model, laneOf, profile, elements } = laned;
    const maxLanes = profile.maxLanes;
    let cancelled = false;
    // @implements COM-1223 — timeline/gantt and mindmap have their own positions.
    const typed = laneOf.size === 0 ? typePositions(profile, model, elements) : null;
    if (typed) {
      setLaidOut({ model, positions: typed });
    } else if (laneOf.size === 0) {
      defaultLayout.layout(model, { direction: profile.direction ?? "LR", nodeSize }).then((positions) => {
        if (!cancelled) setLaidOut({ model, positions });
      });
    } else {
      // Lane headers stand left of the first rank, each in its own lane.
      const steps = { ...model, nodes: model.nodes.filter((n) => n.element_type !== "lane") };
      // @implements COM-1107 — bands by lane; above `maxLanes` participants the lanes collapse.
      const { positions, headers } = computeLaneBands(steps, { laneOf: (n) => laneOf.get(n.id), maxLanes }, nodeSize);
      const left = Math.min(...[...positions.values()].map((p) => p.x)) - DEFAULT_NODE_WIDTH - LANE_HEADER_GAP;
      for (const node of steps.nodes) {
        const lane = laneOf.get(node.id) ?? UNASSIGNED_LANE;
        if (!positions.has(lane)) positions.set(lane, { x: left, y: positions.get(node.id)!.y });
      }
      const collapsed = headers.some((h) => h.collapsed);
      const nodes = collapsed ? model.nodes.map((n) => (n.element_type === "lane" ? { ...n, collapsed } : n)) : model.nodes;
      setLaidOut({ model: { ...model, nodes }, positions });
    }
    return () => {
      cancelled = true;
    };
  }, [laned]);

  // ── Saved layout (COM-1109 layout_store): localStorage, then MCP, then computed ───
  // The scope of a profile without a scoped element is its aspect root; the
  // sidecar refuses an empty scope name.
  const layoutScope = scopeParent ?? profile?.aspect ?? "";
  const [saved, setSaved] = useState<SavedLayout | null>(null);
  useEffect(() => {
    if (!profile) return;
    let cancelled = false;
    setSaved(null);
    void loadLayout(mcp, profile.id, layoutScope).then((s) => {
      if (!cancelled) setSaved(s);
    });
    return () => {
      cancelled = true;
    };
  }, [mcp, profile?.id, layoutScope]);
  const relayout = useCallback(async () => {
    if (!profile) return;
    await clearLayout(mcp, profile.id, layoutScope);
    setSaved(null);
  }, [mcp, profile, layoutScope]);

  // A node created from the palette sits at its drop point until the reload
  // that follows the write hands it back to the layout.
  const [dropPositions, setDropPositions] = useState<Map<string, Point>>(new Map());
  const positions = useMemo(() => {
    const base = laidOut ? mergeLayout(laidOut.positions, saved) : new Map<string, Point>();
    return dropPositions.size === 0 ? base : new Map([...base, ...dropPositions]);
  }, [laidOut, saved, dropPositions]);

  const reactFlowRef = useRef<ReactFlowInstance<FlowNode, FlowEdge> | null>(null);
  const handleInit = useCallback((instance: ReactFlowInstance<FlowNode, FlowEdge>) => {
    reactFlowRef.current = instance;
  }, []);
  const canvasRef = useRef<HTMLDivElement>(null);

  // ── Edit handlers (COM-1099) ─────────────────────────────────────────
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const [connectRefusal, setConnectRefusal] = useState<string | null>(null);
  const [connectPicker, setConnectPicker] = useState<{
    source: string;
    target: string;
    types: string[];
  } | null>(null);

  /** @implements COM-1100 — the allowed types for a drawn connection, or null when its ends are unknown. */
  const connectAllowed = useCallback(
    (connection: Connection | Edge) => {
      if (!model || !connection.source || !connection.target) return null;
      if (connection.source === connection.target) return null;
      const source = model.nodes.find((n) => n.id === connection.source);
      const target = model.nodes.find((n) => n.id === connection.target);
      if (!source || !target) return null;
      return allowedRelTypes(methodology, source, target, model);
    },
    [model, methodology],
  );

  const { apply, undo } = edits;
  const editHandlers = useMemo<GraphEditHandlers>(
    () => ({
      // @implements COM-1100 — isValidConnection asks allowed_rel_types
      isValidConnection: (connection) => (connectAllowed(connection)?.types.length ?? 0) > 0,
      // @implements COM-1100 — onConnect takes the type from choose_connect_type
      onConnect: (connection) => {
        const allowed = connectAllowed(connection);
        if (!allowed || !profile) return;
        setConnectRefusal(null);
        setConnectPicker(null);
        const choice = chooseConnectType(allowed, profile);
        if (choice.defaultType) {
          const relType = choice.defaultType.name;
          void apply({ kind: "connect", source: connection.source, relType, target: connection.target, role: relType });
        } else if (choice.picker) {
          setConnectPicker({
            source: connection.source,
            target: connection.target,
            types: choice.picker.map((rt) => rt.name),
          });
        } else {
          setConnectRefusal(allowed.refusal ?? "No relationship type is allowed");
        }
      },
      // @implements COM-1109 — layout_store: a dragged node's position goes to
      // localStorage at once, then to the sidecar; never to an element file.
      onNodeDragStop: (_event, node) => {
        if (!profile) return;
        const point = { x: node.position.x, y: node.position.y };
        setSaved((s) => ({ ...(s ?? {}), [node.id]: point }));
        void saveNodePosition(mcp, profile.id, layoutScope, node.id, point);
      },
      onNodesDelete: (nodes) => setPendingDelete(nodes[0]?.id ?? null),
      onRename: (id, title) => void apply({ kind: "rename", id, title }),
      onEdgesDelete: (edges) => {
        for (const edge of edges) {
          const drawn = model?.edges.find((e) => e.id === edge.id);
          // A lifted edge belongs to an embedded row, not to the node it is drawn on.
          if (!drawn || (drawn as { rowMarker?: string }).rowMarker) continue;
          void apply({ kind: "disconnect", source: drawn.source, relType: drawn.relType, target: drawn.target, role: drawn.role });
        }
      },
    }),
    [apply, connectAllowed, layoutScope, mcp, model, profile],
  );

  const confirmDelete = useCallback(async () => {
    if (!pendingDelete) return;
    setDeleting(true);
    await apply({ kind: "delete", id: pendingDelete, confirmed: true });
    setDeleting(false);
    setPendingDelete(null);
  }, [apply, pendingDelete]);

  // Ctrl/Cmd+Z applies the top of the undo stack through the same pipeline.
  useEffect(() => {
    if (!canEdit) return;
    function onKeyDown(e: KeyboardEvent) {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.key.toLowerCase() !== "z") return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) return;
      e.preventDefault();
      void undo();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canEdit, undo]);

  // ── Drill-down (COM-1224) ────────────────────────────────────────────
  /** @implements COM-1224 — drill_into: the node becomes the scope; scope and type go to the address. */
  const drillInto = useCallback(
    (id: string) => {
      const next = drillDown({ scope: level.scope, selected: selectedId, type: typeId }, id);
      goLevel({ scope: next.scope, type: next.type });
    },
    [goLevel, level.scope, selectedId, typeId],
  );
  // Enter drills into the selected node.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== "Enter" || !selectedId || selectedId === level.scope) return;
      const target = e.target as HTMLElement | null;
      if (target && (["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(target.tagName) || target.isContentEditable)) return;
      if (!model?.nodes.some((n) => n.id === selectedId && n.element_type !== "lane")) return;
      e.preventDefault();
      drillInto(selectedId);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drillInto, level.scope, model, selectedId]);

  // ── Palette (COM-1102) ───────────────────────────────────────────────
  const [paletteOpen, setPaletteOpen] = useState(false);
  /** The type picked from the palette and where it was dropped, canvas-relative. */
  const [placing, setPlacing] = useState<{ type: string; x: number; y: number; title: string } | null>(null);
  const [paletteError, setPaletteError] = useState<string | null>(null);

  const startPlacing = useCallback((type: string, clientX?: number, clientY?: number) => {
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return;
    setPlacing({
      type,
      x: clientX === undefined ? rect.width / 2 : clientX - rect.left,
      y: clientY === undefined ? rect.height / 2 : clientY - rect.top,
      title: "",
    });
    setPaletteOpen(false);
  }, []);

  const createPlaced = useCallback(async () => {
    if (!placing || !profile || !elements) return;
    const title = placing.title.trim();
    if (!title) return;
    setPlacing(null);
    setPaletteError(null);
    let id: string;
    try {
      const prefix = nextIdFor(elements, profile.aspect, placing.type).replace(/-\d+$/, "");
      const allocated = await mcp.callToolJson<{ status: string; id?: string; message?: string }>("allocate_id", {
        prefix,
      });
      if (allocated.status === "error" || !allocated.id) throw new Error(allocated.message || "allocate_id failed");
      id = allocated.id;
    } catch (e: unknown) {
      setPaletteError(e instanceof Error ? e.message : String(e));
      return;
    }
    const rect = canvasRef.current?.getBoundingClientRect();
    const dropPoint = reactFlowRef.current?.screenToFlowPosition({
      x: (rect?.left ?? 0) + placing.x,
      y: (rect?.top ?? 0) + placing.y,
    });
    if (dropPoint) setDropPositions(new Map([[id, dropPoint]]));
    const created = await apply({
      kind: "create",
      element: {
        id,
        aspect: profile.aspect,
        element_type: placing.type,
        title,
        status: "draft",
        parent: scopeParent,
        children: [],
        relationships: {},
        derived_from: [],
        tags: [],
      },
    });
    // The drop point is saved after a successful create only.
    if (created && dropPoint) {
      setSaved((s) => ({ ...(s ?? {}), [id]: dropPoint }));
      await saveNodePosition(mcp, profile.id, layoutScope, id, dropPoint);
    }
    setDropPositions(new Map());
  }, [layoutScope, placing, profile, elements, mcp, apply, scopeParent]);

  // ── Render ───────────────────────────────────────────────────────────
  if (loadError) return <ErrorBanner message={loadError} hint={uiText("traceMapMcpHint")} onRetry={retry} />;
  if (!elements || !laidOut || !profile)
    return <LoadingState message={uiText("traceMapLoading")} source={uiText("sourceElementList")} onRetry={retry} />;

  const error = edits.error ?? paletteError ?? connectRefusal;
  const createTypes = profile.create ?? [];
  // The type switch changes the drawing, not the profile the Editor reports.
  const baseProfileId = baseProfile?.id ?? profile.id;
  return (
    <div
      className="trace-map-view"
      data-testid="view-editor"
      data-spec-id="SCR-009"
      data-profile-id={baseProfileId}
      data-type-id={typeId}
      data-layout-scope={layoutScope}
      data-editable={canEdit ? "true" : "false"}
    >
      <div className="trace-map-budget">
        <select
          data-testid="graph-editor-profile"
          aria-label="Graph profile"
          value={baseProfileId}
          onChange={(e) => {
            setPickedProfileId(e.target.value);
            // The scope belongs to the aspect left; a pinned type survives the switch.
            if (level.scope) goLevel({ scope: null, type: level.type });
          }}
        >
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {profileLabel(p)}
            </option>
          ))}
        </select>
        <select
          data-testid="graph-editor-type"
          aria-label="Diagram type"
          value={typeId}
          onChange={(e) => {
            window.localStorage.setItem(LAST_TYPE_KEY, e.target.value);
            setLastType(e.target.value);
            goLevel({ ...level, type: e.target.value });
          }}
        >
          {listApplicableTypes({
            kinds: elements.filter((e) => e.aspect === profile.aspect).map((e) => e.element_type),
          }).map((t) => (
            <option key={t.id} value={t.id} title={t.tip}>
              {t.label}
            </option>
          ))}
          {pluginTypes.map((p) => (
            <option key={p.id} value={typeIdOf(p)}>
              {p.label}
            </option>
          ))}
        </select>
        <button
          className="toolbar-btn"
          data-testid="graph-drill-into"
          disabled={!selectedId || selectedId === level.scope}
          onClick={() => drillInto(selectedId!)}
        >
          ↘
        </button>
        <button
          className="toolbar-btn"
          data-testid="graph-go-up"
          disabled={!level.scope}
          onClick={() => {
            const next = drillUp({ scope: level.scope, selected: selectedId, type: typeId }, elements);
            goLevel({ scope: next.scope, type: next.type });
            if (next.selected) onSelect(next.selected);
          }}
        >
          ↑
        </button>
        <nav
          data-spec-id="CON-193"
          data-testid="graph-breadcrumb"
          data-address={levelAddress({ scope: level.scope, selected: selectedId, type: typeId })}
        >
          <button className="toolbar-btn" onClick={() => goLevel({ ...level, scope: null })}>
            {profile.aspect.replace(/_/g, " ")}
          </button>
          {crumbs.map((c) => (
            <button key={c.id} className="toolbar-btn" data-crumb-id={c.id} onClick={() => goLevel({ ...level, scope: c.id })}>
              {c.title || c.id}
            </button>
          ))}
        </nav>
        {canEdit && createTypes.length > 0 ? (
          <button
            className={`toolbar-btn${paletteOpen ? " active" : ""}`}
            data-testid="graph-palette-open"
            aria-expanded={paletteOpen}
            data-tip={uiText("graphPaletteTip")}
            onClick={() => setPaletteOpen((open) => !open)}
          >
            +
          </button>
        ) : null}
        {canEdit && paletteOpen ? <GraphPalette types={createTypes} onPick={(type) => startPlacing(type)} /> : null}
        {canEdit ? (
          <button
            className="toolbar-btn"
            data-testid="graph-undo"
            disabled={!edits.canUndo}
            data-tip={uiText("graphUndoTip")}
            onClick={() => void undo()}
          >
            {uiText("graphUndo")}
          </button>
        ) : null}
        <button
          className="toolbar-btn"
          data-testid="graph-relayout"
          data-tip={uiText("graphRelayoutTip")}
          onClick={() => void relayout()}
        >
          {uiText("graphRelayout")}
        </button>
        <button
          className="toolbar-btn"
          data-testid="graph-sequence"
          data-tip={uiText("graphSequenceTip")}
          onClick={() => setViewMode("interaction")}
        >
          {uiText("graphSequence")}
        </button>
        <button
          className="toolbar-btn"
          data-tip={uiText("graphFitTip")}
          onClick={() => reactFlowRef.current?.fitView({ padding: 0.2, duration: 200 })}
        >
          {uiText("graphFit")}
        </button>
      </div>
      {error ? (
        <div className="edit-form-error-banner" role="alert" data-testid="graph-edit-error">
          ⚠️ {error}
        </div>
      ) : null}
      <div className="trace-map-body">
        <div
          className="trace-map-canvas"
          ref={canvasRef}
          onDragOver={canEdit ? (e) => e.preventDefault() : undefined}
          onDrop={
            canEdit
              ? (e) => {
                  const type = e.dataTransfer.getData("application/x-graph-palette-type");
                  if (!type) return;
                  e.preventDefault();
                  startPlacing(type, e.clientX, e.clientY);
                }
              : undefined
          }
        >
          {profile.renderer === "chart" ? (
            <TypeChart type={typeId} model={laidOut.model} />
          ) : (
            <GraphCanvas
              key={`${profile.id}:${scopeParent ?? ""}`}
              model={laidOut.model}
              positions={positions}
              notation={profile.notation}
              selectedId={selectedId}
              // The «unassigned» header stands for no element.
              onSelect={(id) => (id === UNASSIGNED_LANE ? undefined : onSelect(id))}
              // With `edit` a double click renames (COM-1099); read-only it drills in.
              onOpen={(id) => (id === UNASSIGNED_LANE ? undefined : drillInto(id))}
              onInit={handleInit}
              // A time axis is read by panning along it, not fitted into the cell.
              fitMinZoom={profile.layout === "time" ? 0.5 : undefined}
              edit={canEdit ? editHandlers : undefined}
            />
          )}
          {connectPicker ? (
            <div
              className="graph-connect-picker"
              role="menu"
              data-testid="graph-connect-picker"
              style={{ position: "absolute", left: 8, top: 8, zIndex: 5 }}
            >
              {connectPicker.types.map((relType) => (
                <button
                  key={relType}
                  className="toolbar-btn"
                  role="menuitem"
                  onClick={() => {
                    void apply({
                      kind: "connect",
                      source: connectPicker.source,
                      relType,
                      target: connectPicker.target,
                      role: relType,
                    });
                    setConnectPicker(null);
                  }}
                >
                  {relType}
                </button>
              ))}
              <button className="toolbar-btn" onClick={() => setConnectPicker(null)}>
                ✕
              </button>
            </div>
          ) : null}
          {placing ? (
            <input
              autoFocus
              className="graph-toolbar-search"
              data-testid="graph-palette-title"
              aria-label={`Title of the new ${placing.type}`}
              placeholder={uiText("graphPaletteTitlePlaceholder")}
              style={{ position: "absolute", left: placing.x, top: placing.y, zIndex: 5 }}
              value={placing.title}
              onChange={(e) => setPlacing({ ...placing, title: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === "Escape") setPlacing(null);
                if (e.key === "Enter") void createPlaced();
              }}
            />
          ) : null}
        </div>
        <div className="trace-map-inspector">
          <GraphInspector model={laidOut.model} selectedId={selectedId} onNavigate={onSelect} />
        </div>
      </div>
      {pendingDelete ? (
        <ConfirmDialog
          title={uiText("graphDeleteTitle", { id: pendingDelete })}
          message={uiText("graphDeleteMessage", { id: pendingDelete })}
          confirmLabel={uiText("graphDeleteConfirm")}
          danger
          busy={deleting}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setPendingDelete(null)}
        />
      ) : null}
    </div>
  );
}
