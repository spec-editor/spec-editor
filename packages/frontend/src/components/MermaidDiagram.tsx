"use client";
import { resolveColor } from "../styles/theme";
import { useThemeVersion } from "../styles/themeChoice";
import { useCallback, useEffect, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementTree } from "@/mcp/elementList";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { svgNodeToElementId } from "@/diagram/nodeIds";
import {
  MAX_SCALE,
  fitTransform,
  toCssTransform,
  zoomByFactor,
  zoomByWheel,
  type Transform,
} from "@/diagram/viewport";

interface Props {
  aspect: string;
  diagramType?: string;
  nodePath?: string | null;
  filterRelation?: string | null;
  className?: string;
  onNodeClick?: (nodeId: string) => void;
  /** Drill into `elementId`'s scoped sub-diagram. If omitted, drill-down is
   * managed internally (a `drillPath` stack overrides `nodePath` for the
   * `generate_diagram` request). */
  onDrillDown?: (elementId: string) => void;
  /** Pop one level of drill-down. If omitted, handled internally. */
  onDrillUp?: () => void;
  /** The currently-selected element id — its matching SVG node gets a
   * highlight class, without touching the rendered Mermaid SVG itself. */
  selectedId?: string | null;
}

// Debounce window (ms) for telling a single click apart from the first
// half of a double click — mirrors bridge.js's own delayed single-click
// dispatch (see packages/vscode-extension/src/bridge.js, the mouseup
// handler around lastClickTime/lastClickNodeId).
const CLICK_DEBOUNCE_MS = 300;
// A mouseup within this many px of the mousedown is a click; beyond it,
// it was a drag/pan (same threshold the pre-9.3 code already used).
const CLICK_DRAG_THRESHOLD_PX = 4;

/**
 * Nearest ancestor `<g id="...">` of the click target — the raw Mermaid
 * SVG group id (e.g. "flowchart-MOD_001-12"), not yet mapped to an
 * element id. `nodeIds.ts::svgNodeToElementId` does that mapping.
 */
function findSvgGroupId(target: EventTarget | null): string | null {
  let el: HTMLElement | null = target as HTMLElement | null;
  while (el) {
    if ((el.tagName === "g" || el.tagName === "G") && el.getAttribute("id")) {
      return el.getAttribute("id");
    }
    el = el.parentElement;
  }
  return null;
}

// @implements DSC-019
// @implements WID-021
// @implements STE-020
// @implements REQ-129
// @implements COM-2141
export function MermaidDiagram({
  aspect,
  diagramType,
  nodePath,
  filterRelation,
  className,
  onNodeClick,
  onDrillDown,
  onDrillUp,
  selectedId,
}: Props) {
  const mcp = useMcp();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Bumped every time a new SVG is inserted — lets the selection-highlight
  // effect (which never re-renders Mermaid) know it must re-scan.
  const [renderVersion, setRenderVersion] = useState(0);
  const [transform, setTransform] = useState<Transform>({ scale: 1, x: 0, y: 0 });
  const [isPanning, setIsPanning] = useState(false);
  // Uncontrolled drill-down: only used when `onDrillDown` isn't provided
  // (see the props comment). A stack so repeated double-clicks nest, and
  // the breadcrumb bar can show every level ("aspect › A › B").
  const [drillPath, setDrillPath] = useState<string[]>([]);

  const hostRef = useRef<HTMLDivElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const onNodeClickRef = useRef(onNodeClick);
  onNodeClickRef.current = onNodeClick;
  const transformRef = useRef(transform);
  transformRef.current = transform;
  const knownIdsRef = useRef<Set<string>>(new Set());
  const lastClickRef = useRef<{ nodeId: string; time: number }>({ nodeId: "", time: 0 });
  const clickTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const controlled = !!onDrillDown;
  // What the breadcrumb bar shows beyond the aspect root, and what
  // overrides `nodePath` for the diagram request.
  const displayPath = controlled ? (nodePath ? [nodePath] : []) : drillPath;
  const effectiveNodePath =
    displayPath.length > 0 ? displayPath[displayPath.length - 1] : nodePath ?? null;

  // A new aspect, or an externally-driven nodePath change (tree selection,
  // deep link, an aspect chip reset to null) supersedes any drill-down
  // this component was tracking on its own.
  useEffect(() => {
    setDrillPath([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [aspect, nodePath]);

  // Bumped when the colour theme changes (data-theme on <html>, or the OS
  // scheme while Default) so the diagram is re-rendered from the new CSS
  // variables without a reload.
  const themeVersion = useThemeVersion();

  // Element ids known to the project — used to map a raw SVG group id to
  // an element id (see nodeIds.ts). Project-wide, not aspect-scoped, so
  // fetched once.
  useEffect(() => {
    let cancelled = false;
    // REQ-038: shared with the tree/validation panel's read of the same list.
    fetchElementTree<{ elements: Array<{ id: string }> }>(mcp)
      .then((r) => {
        if (cancelled) return;
        knownIdsRef.current = new Set((r.elements || []).map((e) => e.id));
      })
      .catch(() => {
        /* best-effort — an empty set just means clicks won't map to an element */
      });
    return () => {
      cancelled = true;
    };
  }, [mcp]);

  useEffect(() => {
    let c = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const diagramEngine =
          (window as any).__SPEC_EDITOR_DIAGRAM_ENGINE__ || "template";
        const relationScope =
          (window as any).__SPEC_EDITOR_RELATION_SCOPE__ || "";
        const args: Record<string, unknown> = {
          aspect,
          diagram_type: diagramType || "flowchart",
          engine: diagramEngine,
        };
        if (effectiveNodePath) args.node_path = effectiveNodePath;
        if (relationScope) args.relation_scope = relationScope;
        const r = (await mcp.callTool("generate_diagram", args)) as any;
        if (c) return;
        let src = r.content?.[0]?.text;
        if (!src) {
          setError("Empty diagram response");
          return;
        }
        if (src.startsWith("{")) {
          try {
            const p = JSON.parse(src);
            src = p.diagram || p.mermaid || src;
          } catch {
            // not JSON after all — use the raw text as-is
          }
        }

        const vscodeMode = !!(window as any).loadMermaid;
        const mermaid = vscodeMode
          ? await new Promise<any>((resolve) =>
              (window as any).loadMermaid(resolve),
            )
          : (await import("mermaid")).default;

        mermaid.initialize({
          startOnLoad: false,
          theme: "base",
          maxEdges: 3000,
          maxTextSize: 90000,
          securityLevel: "strict",
          suppressErrorRendering: true,
          themeVariables: {
            primaryColor: resolveColor("var(--accent)"),
            primaryTextColor: resolveColor("var(--text)"),
            lineColor: resolveColor("var(--text-muted)"),
            secondaryColor: resolveColor("var(--bg-panel)"),
            tertiaryColor: resolveColor("var(--bg-input)"),
          },
        });

        // Insert SVG into host. The host div is always in DOM (hidden
        // during loading) so hostRef.current is never null.
        setLoading(false); // unhide before inserting SVG
        // Wait for React to flush the state update so hostRef is attached
        await new Promise((r) => setTimeout(r, 0));

        const host = hostRef.current;
        if (!host || c) return;

        const { svg: s } = await mermaid.render(`mermaid-${aspect}`, src);
        if (c) return;
        host.innerHTML = s;
        setRenderVersion((v) => v + 1);
        runFit(host, viewportRef.current);
      } catch (e: any) {
        if (!c) setError(e.message);
      }
    })();
    return () => {
      c = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [aspect, diagramType, effectiveNodePath, mcp, themeVersion]);

  // ── Selection highlight — never touches innerHTML, just a class. ──────
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const groups = host.querySelectorAll<SVGGElement>("g[id]");
    groups.forEach((g) => g.classList.remove("diagram-node--selected"));
    if (!selectedId) return;
    const known = knownIdsRef.current;
    for (const g of groups) {
      const gid = g.getAttribute("id");
      if (gid && svgNodeToElementId(gid, known) === selectedId) {
        g.classList.add("diagram-node--selected");
        break;
      }
    }
  }, [selectedId, renderVersion]);

  // ── Viewport math (fit / zoom / pan) ──────────────────────────────────

  /** Measure the rendered SVG's natural (untransformed) size against the
   * viewport, and set a centered fit transform. Safe to call any number of
   * times — it clears the transform, measures, then immediately sets the
   * real one, so no intermediate frame is ever painted. */
  const runFit = useCallback(
    (hostEl: HTMLDivElement | null, viewportEl: HTMLDivElement | null) => {
      if (!hostEl || !viewportEl) return;
      const svgEl = hostEl.querySelector("svg");
      if (!svgEl) return;
      const prevTransform = hostEl.style.transform;
      hostEl.style.transform = "none";
      const containerRect = viewportEl.getBoundingClientRect();
      const svgRect = svgEl.getBoundingClientRect();
      if (!svgRect.width || !svgRect.height) {
        hostEl.style.transform = prevTransform;
        return;
      }
      const next = fitTransform(
        { width: containerRect.width, height: containerRect.height },
        { width: svgRect.width, height: svgRect.height },
        MAX_SCALE,
        16,
      );
      setTransform(next);
    },
    [],
  );

  const handleFitClick = useCallback(() => {
    runFit(hostRef.current, viewportRef.current);
  }, [runFit]);

  const zoomAtViewportCenter = useCallback((factor: number) => {
    const rect = viewportRef.current?.getBoundingClientRect();
    const center = rect ? { x: rect.width / 2, y: rect.height / 2 } : { x: 0, y: 0 };
    setTransform((t) => zoomByFactor(t, center, factor));
  }, []);

  const handleZoomIn = useCallback(() => zoomAtViewportCenter(1.2), [zoomAtViewportCenter]);
  const handleZoomOut = useCallback(() => zoomAtViewportCenter(1 / 1.2), [zoomAtViewportCenter]);
  const handleReset100 = useCallback(() => {
    const rect = viewportRef.current?.getBoundingClientRect();
    const center = rect ? { x: rect.width / 2, y: rect.height / 2 } : { x: 0, y: 0 };
    setTransform((t) => zoomByFactor(t, center, 1 / t.scale));
  }, []);

  // Native wheel listener (`{ passive: false }`) — React's synthetic
  // onWheel is passive by default, so `preventDefault()` inside it would
  // be a no-op (and log a warning); the page must not scroll while zooming.
  useEffect(() => {
    const vp = viewportRef.current;
    if (!vp) return;
    const handler = (e: WheelEvent) => {
      e.preventDefault();
      const rect = vp.getBoundingClientRect();
      const point = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      setTransform((t) => zoomByWheel(t, point, e.deltaY));
    };
    vp.addEventListener("wheel", handler, { passive: false });
    return () => vp.removeEventListener("wheel", handler);
  }, []);

  // Keyboard +/-/0 — ignored while the user is typing elsewhere on the page.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const t = e.target as HTMLElement | null;
      if (t && (/^(input|textarea|select)$/i.test(t.tagName) || t.isContentEditable)) {
        return;
      }
      if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        zoomAtViewportCenter(1.2);
      } else if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        zoomAtViewportCenter(1 / 1.2);
      } else if (e.key === "0") {
        e.preventDefault();
        runFit(hostRef.current, viewportRef.current);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [runFit, zoomAtViewportCenter]);

  // ── Drill-down / up ────────────────────────────────────────────────

  const drillDown = useCallback(
    (elementId: string) => {
      if (onDrillDown) {
        onDrillDown(elementId);
      } else {
        setDrillPath((prev) => [...prev, elementId]);
      }
    },
    [onDrillDown],
  );

  const drillUp = useCallback(() => {
    if (onDrillUp) {
      onDrillUp();
    } else {
      setDrillPath((prev) => prev.slice(0, -1));
    }
  }, [onDrillUp]);

  const jumpToCrumb = useCallback(
    (depth: number) => {
      // depth 0 == the aspect root (clear all drill-down).
      if (onDrillDown || onDrillUp) {
        // Controlled mode never has more than one extra crumb (the current
        // `nodePath`), so any crumb click here just means "go up".
        onDrillUp?.();
      } else {
        setDrillPath((prev) => prev.slice(0, depth));
      }
    },
    [onDrillDown, onDrillUp],
  );

  // ── Click / double-click / pan detection ──────────────────────────
  // Single click on a node → onNodeClick(elementId), debounced so it
  // doesn't fire ahead of a double click; double click → drill down.
  // A drag beyond CLICK_DRAG_THRESHOLD_PX is a pan, not a click. Mirrors
  // bridge.js's own mousedown/mousemove/mouseup handling, minus the
  // globals — see that file's `applyTransform`/mouseup listener.

  const handleNodeInteraction = useCallback(
    (target: EventTarget | null) => {
      const gid = findSvgGroupId(target);
      if (!gid) return;
      const elementId = svgNodeToElementId(gid, knownIdsRef.current);
      if (!elementId) {
        console.debug("[MermaidDiagram] unmapped SVG node id:", gid);
        return;
      }
      const now = Date.now();
      if (
        lastClickRef.current.nodeId === elementId &&
        now - lastClickRef.current.time < CLICK_DEBOUNCE_MS
      ) {
        // Second click on the same node within the window — a double click.
        if (clickTimerRef.current) {
          clearTimeout(clickTimerRef.current);
          clickTimerRef.current = null;
        }
        lastClickRef.current = { nodeId: "", time: 0 };
        drillDown(elementId);
        return;
      }
      lastClickRef.current = { nodeId: elementId, time: now };
      if (clickTimerRef.current) clearTimeout(clickTimerRef.current);
      clickTimerRef.current = setTimeout(() => {
        if (lastClickRef.current.nodeId === elementId) {
          onNodeClickRef.current?.(elementId);
          lastClickRef.current = { nodeId: "", time: 0 };
        }
        clickTimerRef.current = null;
      }, CLICK_DEBOUNCE_MS);
    },
    [drillDown],
  );

  // @implements STE-021
  const handleViewportMouseDown = useCallback((e: React.MouseEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const startX = e.clientX;
    const startY = e.clientY;
    const originX = transformRef.current.x;
    const originY = transformRef.current.y;
    let moved = false;
    setIsPanning(true);

    function onMove(ev: MouseEvent) {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (Math.abs(dx) > CLICK_DRAG_THRESHOLD_PX || Math.abs(dy) > CLICK_DRAG_THRESHOLD_PX) {
        moved = true;
      }
      setTransform((t) => ({ scale: t.scale, x: originX + dx, y: originY + dy }));
    }
    function onUp(ev: MouseEvent) {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      setIsPanning(false);
      if (moved) return; // it was a pan, not a click
      handleNodeInteraction(ev.target);
    }
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }, [handleNodeInteraction]);

  // Double click on empty space (no SVG node under the cursor) = fit.
  // Double clicks *on* a node are handled entirely by the mouseup-based
  // debounce above — this only fires for the empty-space case.
  const handleBackgroundDoubleClick = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (findSvgGroupId(e.target)) return;
      runFit(hostRef.current, viewportRef.current);
    },
    [runFit],
  );

  // @implements COM-2141: the .puml text comes from the server (same selection and
  // diagram type as the view); the frontend only downloads it with the theme.
  const handleExportPlantuml = async () => {
    try {
      const args: Record<string, unknown> = {
        aspect,
        diagram_type: diagramType || "flowchart",
        format: "plantuml",
      };
      const relationScope = (window as any).__SPEC_EDITOR_RELATION_SCOPE__ || "";
      if (effectiveNodePath) args.node_path = effectiveNodePath;
      if (relationScope) args.relation_scope = relationScope;
      const r = (await mcp.callTool("generate_diagram", args)) as any;
      const p = JSON.parse(r.content?.[0]?.text || "{}");
      if (!p.diagram) throw new Error(p.error || "Empty PlantUML response");
      const save = (name: string, text: string) => {
        const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = name;
        a.click();
        URL.revokeObjectURL(url);
      };
      save(`${aspect}-${diagramType || "flowchart"}.puml`, p.diagram);
      save(p.theme_file || "_theme.iuml", p.theme || "");
    } catch (e: any) {
      setError(e.message);
    }
  };

  // Animate diagram transitions
  var switchingClass = loading ? " switching" : "";

  if (error) {
    // A Mermaid parse error is a diagram-text problem, not a connectivity
    // one — saying "start the MCP server" here sent a user looking in the
    // wrong place (real case: a title with ':' inside a timeline diagram).
    const isParseError = /parse error|syntax error|got '/i.test(error);
    return (
      <ErrorBanner
        message={error}
        hint={
          isParseError
            ? `Mermaid could not parse the generated ${diagramType} diagram for "${aspect}". Try another diagram type, or report the element whose title appears in the error.`
            : "Make sure the MCP server is running: spec-editor mcp --transport http"
        }
      />
    );
  }

  const crumbs = [aspect.replace(/_/g, " "), ...displayPath];

  return (
    <>
      {loading && <LoadingState message={`Generating ${aspect} diagram...`} />}
      <div
        className={`panel panel-padded diagram-container${switchingClass} ${className || ""}`}
        style={{ display: loading ? "none" : "flex", flexDirection: "column" }}
        data-spec-id="WID-010"
      >
        <div className="diagram-breadcrumbs" data-spec-id="WID-021">
          {crumbs.map((label, i) => {
            const isCurrent = i === crumbs.length - 1;
            return (
              <span key={i} className="diagram-breadcrumb-item">
                {i > 0 && <span className="diagram-breadcrumb-sep">›</span>}
                {isCurrent ? (
                  <span className="diagram-breadcrumb diagram-breadcrumb--current">{label}</span>
                ) : (
                  <button
                    type="button"
                    className="diagram-breadcrumb"
                    onClick={() => jumpToCrumb(i)}
                    data-tip="Jump back up to this level of the diagram."
                  >
                    {label}
                  </button>
                )}
              </span>
            );
          })}
          {displayPath.length > 0 && (
            <button
              type="button"
              className="diagram-breadcrumb-up"
              onClick={drillUp}
              data-tip="Go up one level in the diagram, to the parent element."
            >
              ↑ Up
            </button>
          )}
        </div>

        <div
          ref={viewportRef}
          className={`diagram-viewport${isPanning ? " diagram-viewport--panning" : ""}`}
          onMouseDown={handleViewportMouseDown}
          onDoubleClick={handleBackgroundDoubleClick}
        >
          <div
            className="diagram-toolbar"
            onMouseDown={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            data-spec-id="WID-021"
          >
            <button type="button" data-tip="Zoom out (-)." onClick={handleZoomOut}>
              −
            </button>
            <span className="diagram-toolbar-zoom">{Math.round(transform.scale * 100)}%</span>
            <button type="button" data-tip="Zoom in (+)." onClick={handleZoomIn}>
              +
            </button>
            <button type="button" data-tip="Scale the diagram so the whole thing is visible (0)." onClick={handleFitClick}>
              Fit
            </button>
            <button type="button" data-tip="Return the diagram to its default zoom level." onClick={handleReset100}>
              100%
            </button>
            <button
              type="button"
              data-spec-id="CON-180"
              data-testid="export-plantuml"
              data-tip="Download the shown diagram as a .puml file together with its _theme.iuml."
              onClick={handleExportPlantuml}
            >
              .puml
            </button>
          </div>
          <div
            ref={hostRef}
            className="diagram-transform"
            style={{ transform: toCssTransform(transform) }}
          />
        </div>
      </div>
    </>
  );
}
