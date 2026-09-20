"use client";

import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import Head from "next/head";
import { useMcp } from "@/mcp/McpContext";
import { useSseEvents } from "@/mcp/useSseEvents";
import { formatMetrics, isMetricsEmpty, type MetricsResult } from "@/mcp/metrics";
import { MermaidDiagram } from "@/components/MermaidDiagram";
import { ElementDetail } from "@/components/ElementDetail";
import { ValidationPanel } from "@/components/ValidationPanel";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { EditToolbar } from "@/components/edit/EditToolbar";
import {
  SectionTabs,
  SubViewTabs,
  defaultViewForSection,
  lastOrDefaultViewForSection,
  saveLastViewForSection,
  saveViewMode,
  sectionOfView,
  loadViewMode,
  type ViewSection,
} from "@/components/ViewSwitcher";
import { parseDeepLinkParams } from "@/routing/deeplink";
import { viewHasOwnInspector } from "@/views/inspectorPolicy";
import { Sidebar } from "@/components/sidebar/Sidebar";
import {
  loadSidebarTab,
  loadSidebarVisible,
  saveSidebarTab,
  saveSidebarVisible,
  sidebarTabForView,
  type SidebarTab,
} from "@/components/sidebar/model";
import { useResizable } from "@/layout/useResizable";
import { useSelection } from "@/shell/selection";
import { useFindView, useHeaderActions, useRegisteredSections, useViewTools } from "@/shell/registry";
import { usePluginsReady } from "@/shell/pluginLoader";
import { addPluginLoadNotice } from "@/shell/PluginLoadNotice";
import type { ViewComponentProps } from "@/shell/types";

interface MethodologyResult {
  aspects: Array<{ name: string; title: string; default_diagram?: string }>;
}

/** Task (polish pass): persisted "last chosen diagram aspect" — restored on
 * load when it still exists in the methodology's aspect list, so a reload
 * doesn't always dump the user back on the methodology's first aspect
 * (`sources`). A deep link (`?element=`/`?view=`) never touches
 * `diagramAspect` itself (see `routing/deeplink.ts`), so restoring this
 * fallback can't ever override one. */
const DIAGRAM_ASPECT_STORAGE_KEY = "specEditor.diagramAspect";

/** SSR-safe read of the persisted diagram aspect; never throws. */
function loadStoredDiagramAspect(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(DIAGRAM_ASPECT_STORAGE_KEY);
  } catch {
    return null;
  }
}

/** SSR-safe persist of the diagram aspect; silently no-ops if storage is
 * unavailable (private browsing, VSCode webview restrictions). */
function saveStoredDiagramAspect(aspect: string | null): void {
  if (typeof window === "undefined" || !aspect) return;
  try {
    window.localStorage.setItem(DIAGRAM_ASPECT_STORAGE_KEY, aspect);
  } catch {
    // no-op
  }
}

// Detect VSCode WebView — hide the left panel to avoid duplicating
// VSCode's built-in tree view.
const isVscodeWebView =
  typeof window !== "undefined" &&
  (window.location.protocol === "vscode-webview:" ||
    typeof (window as any).acquireVsCodeApi !== "undefined");

export default function Home() {
  const mcp = useMcp();
  const [connected, setConnected] = useState(false);
  const [diagramAspect, setDiagramAspect] = useState<string | null>(null);
  const [nodePath, setNodePath] = useState<string | null>(null);
  // Phase 11.3a: the selected element + current view live in the shared
  // `shell/selection.ts` store — not local `useState` — so a Pro-
  // registered header action/view tool/sidebar tree (none of which get a
  // bespoke callback prop from this component) can read/change them too.
  // See that module's doc comment.
  const { selectedId: selectedElementId, viewMode, selectElement: setSelectedElementId, setViewMode } =
    useSelection();
  const [metrics, setMetrics] = useState<MetricsResult | null>(null);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [aspects, setAspects] = useState<string[]>([]);
  const [aspectDefaults, setAspectDefaults] = useState<Record<string, string>>(
    {},
  );
  const [activeDiagramType, setActiveDiagramType] = useState<string>("graph");
  const [validTypes, setValidTypes] = useState<Set<string>>(new Set());
  const [dirty, setDirty] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  // Sidebar visibility: visible by default on the web, hidden by default
  // in the VSCode webview (task 9.1) — persisted independently of that
  // default so the toggle itself is remembered across reloads.
  const [sidebarVisible, setSidebarVisible] = useState(() => loadSidebarVisible(!isVscodeWebView));
  const [sidebarTab, setSidebarTab] = useState<SidebarTab>(() => loadSidebarTab());
  const [showDetail, setShowDetail] = useState(false);
  const [bottomTab, setBottomTab] = useState<"metrics" | "validation">(
    "metrics",
  );

  // ── Owner decision (2026-09-20) #3: resizable side panels ───────────
  // `.panel-left` (the sidebar) and `.panel-right` (Element Detail) each
  // get their own drag handle + persisted width; `.panel-center` keeps
  // `min-width: 0` in `globals.css` so it's the one that actually shrinks.
  const panelLeft = useResizable({
    storageKey: "specEditor.panelLeftWidth",
    defaultWidth: 260,
    min: 180,
    max: 560,
    grow: "right",
  });
  const panelRight = useResizable({
    storageKey: "specEditor.panelRightWidth",
    defaultWidth: 320,
    min: 240,
    max: 720,
    grow: "left",
  });

  // Phase 11.3a: `viewMode` now starts as the shared store's default
  // ("diagram") on every load, then restores the persisted value here —
  // it used to be a lazy `useState(() => loadViewMode())` initializer,
  // which isn't available for a module-level store shared with Pro
  // components. Runs once; harmless if it fires after a deep link (below)
  // already set a different view, since deep links always run in the
  // SAME effect batch on first mount and React applies both before paint.
  useEffect(() => {
    setViewMode(loadViewMode());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    saveViewMode(viewMode);
    // UX audit fix (2026-09-20): remember this view as the active
    // section's own "last used" one, so re-clicking that section's tab
    // (`SectionTabs`) lands back here instead of always its default view.
    saveLastViewForSection(sectionOfView(viewMode), viewMode);
  }, [viewMode]);

  useEffect(() => {
    saveStoredDiagramAspect(diagramAspect);
  }, [diagramAspect]);

  useEffect(() => {
    saveSidebarVisible(sidebarVisible);
  }, [sidebarVisible]);

  useEffect(() => {
    saveSidebarTab(sidebarTab);
  }, [sidebarTab]);

  // ── Task 9.1: the active sidebar tab and the active view's section
  // stay in sync. Changing the view (from `SubViewTabs`, a diagram
  // click, a deep link, ...) re-derives the tab from its section;
  // `handleSectionChange` below does the other direction (choosing a
  // section jumps to its last-used/default view, which then re-syncs
  // here to the same tab — a converging no-op). `registeredSections` is
  // read (reactively — `useRegisteredSections`) purely as an extra
  // dependency: a requested view whose section isn't registered YET
  // resolves to the first-registered section here (`sectionOfView`'s own
  // fallback) until a matching Pro section registers, at which point this
  // effect must re-run and correct the tab EVEN THOUGH `viewMode` itself
  // didn't change — fix, 2026-09-20 acceptance (view-registration race).
  const registeredSections = useRegisteredSections();
  useEffect(() => {
    const expected = sidebarTabForView(viewMode);
    setSidebarTab((prev) => (prev === expected ? prev : expected));
  }, [viewMode, registeredSections]);

  // ── UX audit fix (2026-09-20): the app bar's `SectionTabs` (row 1,
  // always the same three tabs in the same place) drive this — the old
  // `.sidebar-tabs` strip inside the sidebar itself is gone. Clicking a
  // section opens its last-used sub-view if there is one, else its
  // default. `SidebarTab`/`ViewSection` share the same registry ids. ───
  const handleSectionChange = useCallback((section: ViewSection) => {
    setSidebarTab(section);
    setViewMode(lastOrDefaultViewForSection(section));
  }, [setViewMode]);

  // ── Deep link: `?element=<id>` (→ just select it) / `?view=<mode>`
  // (task 9.1, → switch view, independently of `?element=`). Applied once
  // on load, same way the VSCode/JetBrains bridge's INITIAL_ELEMENT is —
  // see below. ───────────────────────────────────────────────────────────
  useEffect(() => {
    if (typeof window === "undefined") return;
    const { viewMode: linkViewMode, elementId } = parseDeepLinkParams(window.location.search);
    if (!elementId && !linkViewMode) return;
    if (elementId) setSelectedElementId(elementId);
    if (linkViewMode) {
      // Views with their own built-in inspector (any `?view=` target)
      // render it directly off `selectedId` — showing the generic outer
      // "Element Detail" panel too would just duplicate it side by side.
      setViewMode(linkViewMode);
    } else if (elementId) {
      // `?element=` alone leaves the view mode untouched — most commonly
      // the default "diagram" view, whose only detail panel *is* this one.
      setShowDetail(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const diagramTypes = [
    { name: "graph", label: "Graph", tip: "Show elements and their relationships as a node-and-arrow graph." },
    { name: "flowchart", label: "Flowchart", tip: "Show elements as a top-down flowchart of their relationships." },
    { name: "kanban", label: "Kanban Board", aspect: "sources", tip: "Show sources as columns on a Kanban board." },
    { name: "sequence", label: "Sequence", tip: "Show elements as a sequence diagram of interactions over time." },
    { name: "class", label: "Class", tip: "Show elements as classes with their attributes and relationships." },
    { name: "er", label: "ER", tip: "Show elements as an entity-relationship diagram." },
    { name: "state", label: "State", tip: "Show elements as states with the transitions between them." },
    { name: "gantt", label: "Gantt", tip: "Show elements laid out on a Gantt chart timeline." },
    { name: "pie", label: "Pie", tip: "Show elements as a pie chart proportioned by count." },
    { name: "mindmap", label: "Mind Map", tip: "Show elements as a mind map radiating from the aspect." },
    { name: "timeline", label: "Timeline", tip: "Show elements placed along a chronological timeline." },
    { name: "sankey", label: "Sankey", tip: "Show relationships between elements as a Sankey flow diagram." },
  ];

  // Read initial element and filters from VSCode/JetBrains bridge
  const win = typeof window !== "undefined" ? (window as any) : null;
  const initElement = win?.INITIAL_ELEMENT || null;
  const initFilterRelation = win?.FILTER_RELATION || null;

  // ── SSE real-time updates ──────────────────────────────────────

  useSseEvents({
    onElementUpdated: useCallback(() => {
      setDirty(true);
    }, []),
    onProjectSwitched: useCallback(() => {
      setRefreshKey((k) => k + 1);
    }, []),
  });

  // ── VSCode/JetBrains bridge: listen for selectElement messages ─

  useEffect(() => {
    if (typeof window === "undefined") return;

    function onMessage(e: MessageEvent) {
      const m = e.data;
      if (!m || m.type !== "specEditor") return;

      if (m.event === "selectElement" && m.elementId) {
        const elId: string = m.elementId;
        if (elId.includes("-") && /^[A-Z]+-/.test(elId)) {
          // Element ID: find its aspect, set as selected
          mcp
            .callToolJson<{ elements: any[] }>("list_all_elements", {})
            .then((list) => {
              const found = (list.elements || []).find(
                (e: any) => e.id === elId,
              );
              if (found) {
                setDiagramAspect(found.aspect);
                setNodePath(elId);
                setSelectedElementId(elId);
                setShowDetail(true);
                setActiveDiagramType(aspectDefaults[found.aspect] || "graph");
              }
            })
            .catch(() => {});
        } else if (aspects.includes(elId)) {
          setDiagramAspect(elId);
          setNodePath(null);
          setActiveDiagramType(aspectDefaults[elId] || "graph");
        }
      } else if (m.event === "elementsChanged") {
        setDirty(true);
      } else if (m.event === "projectLoaded") {
        setRefreshKey((k) => k + 1);
        setDirty(false);
      } else if (m.event === "refreshDiagram") {
        setRefreshKey((k) => k + 1);
      }
    }

    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [aspects, mcp, setSelectedElementId]);

  // ── Initialization ─────────────────────────────────────────────

  useEffect(() => {
    (async () => {
      try {
        await mcp.initialize();
        setConnected(true);
        setError(null);

        const method = await mcp.callToolJson<MethodologyResult>(
          "get_methodology",
          {},
        );
        const aspectNames = (method.aspects || []).map((a) => a.name);
        setAspects(aspectNames);

        // Build default diagram map from methodology
        const defaults: Record<string, string> = {};
        for (const a of method.aspects || []) {
          if (a.default_diagram) {
            defaults[a.name] = a.default_diagram;
          }
        }
        setAspectDefaults(defaults);

        // Determine first aspect and its default diagram type
        let firstAspect: string | null = null;
        let initialType = "graph";

        // Set initial aspect from bridge, or first aspect
        if (initElement && aspectNames.includes(initElement)) {
          firstAspect = initElement;
          initialType = defaults[initElement] || "graph";
        } else if (initElement && initElement.includes("-")) {
          try {
            const list = await mcp.callToolJson<{ elements: any[] }>(
              "list_all_elements",
              {},
            );
            const found = (list.elements || []).find(
              (e: any) => e.id === initElement,
            );
            if (found) {
              firstAspect = found.aspect;
              initialType = defaults[found.aspect] || "graph";
              setNodePath(initElement);
            } else {
              firstAspect = aspectNames[0];
              initialType = defaults[aspectNames[0]] || "graph";
            }
          } catch {
            firstAspect = aspectNames[0];
            initialType = defaults[aspectNames[0]] || "graph";
          }
        } else {
          // No bridge-provided element — fall back to the persisted "last
          // chosen aspect" (task: polish pass P6) when it's still valid for
          // this methodology, else the methodology's first aspect (the
          // pre-existing behavior).
          const storedAspect = loadStoredDiagramAspect();
          if (storedAspect && aspectNames.includes(storedAspect)) {
            firstAspect = storedAspect;
            initialType = defaults[storedAspect] || "graph";
          } else {
            firstAspect = aspectNames[0] || null;
            initialType = firstAspect ? (defaults[firstAspect] || "graph") : "graph";
          }
        }

        setDiagramAspect(firstAspect);
        setActiveDiagramType(initialType);

        // run_metrics is fetched separately from the calls above: a
        // metrics-only failure (or a transient empty result — see below)
        // should not block the tree/diagram from loading.
        try {
          // The MCP server's project cache can still be warming up when
          // run_metrics runs concurrently with another tool call that
          // triggers the initial project load (e.g. ElementTree's
          // list_all_elements, fired from its own mount effect around the
          // same time). When that race loses, run_metrics returns a
          // well-formed but all-zero result instead of an error. Retry a
          // few times, with a growing delay, so the concurrent calls have
          // time to settle before we give up and show "not loaded".
          const retryDelaysMs = [400, 800];
          let m = await mcp.callToolJson<MetricsResult>("run_metrics", {});
          for (let i = 0; isMetricsEmpty(m) && i < retryDelaysMs.length; i++) {
            await new Promise((resolve) => setTimeout(resolve, retryDelaysMs[i]));
            m = await mcp.callToolJson<MetricsResult>("run_metrics", {});
          }
          setMetrics(m);
          setMetricsError(null);
        } catch (err) {
          setMetrics(null);
          setMetricsError(
            err instanceof Error ? err.message : "Failed to load metrics",
          );
        }
      } catch {
        setError(
          "MCP server not available. Start: spec-editor mcp --transport http",
        );
      }
    })();
  }, [mcp, initElement]);

  const fm = useMemo(() => formatMetrics(metrics), [metrics]);

  // Task 9.1/9.3: a single click on a diagram node selects it and opens
  // the detail panel ONLY — it used to also drill down (`setNodePath`),
  // which conflated "inspect" with "navigate". Drill-down/drill-up move
  // into `MermaidDiagram` itself (double-click, breadcrumbs, "up") — see
  // the `onDrillDown`/`onDrillUp` TODO below, wired up once that task
  // ships them as props.
  const handleNodeClick = useCallback(
    (nodeId: string) => {
      setSelectedElementId(nodeId);
      setShowDetail(true);
    },
    [setSelectedElementId],
  );

  const handleElementSelect = useCallback(
    (elementId: string) => {
      setSelectedElementId(elementId);
      setShowDetail(true);
      // Also focus diagram on this element's aspect
      mcp
        .callToolJson<{ elements: any[] }>("list_all_elements", {})
        .then((list) => {
          const found = (list.elements || []).find(
            (e: any) => e.id === elementId,
          );
          if (found && found.aspect) {
            setDiagramAspect(found.aspect);
            setNodePath(elementId);
          }
        })
        .catch(() => {});
    },
    [mcp, setSelectedElementId],
  );

  const handleDetailNavigate = useCallback(
    (targetId: string) => {
      handleElementSelect(targetId);
    },
    [handleElementSelect],
  );

  // ── Task 9.6 (EditToolbar/ElementDetail wiring, mounted by task 9.5) ──
  // `write_element`/`delete_element` already fire an `element_updated` SSE
  // event (`src/mcp/server.py`) that both `ElementTree` and `OpsTree`
  // listen for on their own — this just also nudges the diagram, which is
  // deliberately manual elsewhere (the "🔄 Update" banner above) but
  // should be immediate right after the user's own create/edit/delete.
  const handleElementCreated = useCallback((id: string) => {
    setSelectedElementId(id);
    setShowDetail(true);
    setRefreshKey((k) => k + 1);
  }, [setSelectedElementId]);

  const handleElementChanged = useCallback(
    (_id: string, _action: "created" | "updated" | "deleted") => {
      // Refresh the diagram/tree for every write. On "deleted" the panel
      // is deliberately left open: `ElementDetail` shows its own
      // "Element X deleted." placeholder (task 9.6 contract, covered by
      // tests/test_e2e_edit.py) instead of being closed from here.
      setRefreshKey((k) => k + 1);
    },
    [],
  );

  // ── Owner decision (2026-09-20) #1: selecting an aspect — from the
  // header chip (sidebar collapsed) or the Spec tree's aspect header
  // (sidebar open, `ElementTree`'s `onSelectAspect`) — does exactly what
  // the chip always did: put it on the diagram, clear any drill-down,
  // pick its methodology default diagram type, and force a diagram
  // refresh. It additionally switches to Diagram view when some other
  // view is active, since the tree header is reachable from any view
  // (the chip itself only ever rendered while already in Diagram/Trace).
  const handleSelectAspect = useCallback(
    (a: string) => {
      setDiagramAspect(a);
      setNodePath(null);
      setActiveDiagramType(aspectDefaults[a] || "graph");
      setRefreshKey((k) => k + 1);
      setViewMode("diagram");
    },
    [aspectDefaults, setViewMode],
  );

  // ── Validate diagram types via bridge.js ───────────────────────

  useEffect(() => {
    if (!diagramAspect || !connected) return;
    setValidTypes(new Set());
    const w = window as any;
    if (w._validateDiagramTypes) w._validateDiagramTypes(diagramAspect);
    const iv = setInterval(() => {
      const res = (window as any)._validDiagramTypes || {};
      const ok = diagramTypes.filter(
        (dt) => res[diagramAspect + ":" + dt.name] !== false,
      );
      if (ok.length > 0) {
        setValidTypes(new Set(ok.map((dt) => dt.name)));
      }
    }, 500);
    setTimeout(() => clearInterval(iv), 10000);
    return () => clearInterval(iv);
  }, [diagramAspect, connected]);

  // ── Phase 11.3a: everything but "diagram" now renders through the
  // registry — `findView`'s `component`/`tools` for the active view, plus
  // any cross-boundary `tools` a plugin attached to it via
  // `registerViewTools` (Pro's "⟲ Reengineer from code…" on the shell's
  // own Diagram/Trace, in particular). `viewProps` is the generic contract
  // every registered view/tools component receives — see
  // `shell/types.ts`'s `ViewComponentProps`. `useFindView` (unlike a plain
  // `findView` call) subscribes to the registry, so the moment a Pro
  // bundle registers a matching view id, `activeView` picks it up and this
  // component re-renders with it — no reload needed. ─────────────────────
  const activeView = useFindView(viewMode)?.view;
  const headerActions = useHeaderActions();
  const crossViewTools = useViewTools(viewMode);
  const viewProps: ViewComponentProps = useMemo(
    () => ({ selectedId: selectedElementId, onSelect: setSelectedElementId, setViewMode }),
    [selectedElementId, setSelectedElementId, setViewMode],
  );
  const ActiveViewComponent = viewMode !== "diagram" ? activeView?.component : undefined;
  const ActiveViewTools = activeView?.tools;

  // ── Fix (view-registration race, 2026-09-20 acceptance): a requested
  // view not registered YET (persisted `specEditor.viewMode` from a
  // session with a Pro bundle, a `?view=` deep link, or the
  // VSCode/JetBrains bridge's "open pipeline" message — all of which can
  // arrive before `shell/pluginLoader.ts`'s async load has resolved) must
  // never be silently reset to "diagram". `viewMissing` below drives the
  // `view-pending` placeholder in the center panel (rendered for as long
  // as it stays true, regardless of load status — see the render below);
  // this effect ONLY decides whether/when to give up on it for real: once
  // `usePluginsReady()` reports every plugin's load attempt has settled
  // AND the view is STILL nowhere in the registry, surface the existing
  // non-blocking notice and fall back to the Spec section's own default
  // view (mirrors the pre-fix "unknown view -> diagram" behavior, but
  // only once nothing more is coming). `notifiedMissingViewRef` guards
  // against firing twice for the same still-missing id (e.g. React Strict
  // Mode's dev-only double-invoked effect). "diagram" itself is exempt —
  // it's registered synchronously at module scope (`shell/specSection.ts`)
  // before this component's first render, so `activeView` always resolves
  // for it; the explicit check just keeps this from ever fighting with
  // the hard-coded `viewMode === "diagram"` render branch below. ────────
  const pluginsReady = usePluginsReady();
  const viewMissing = viewMode !== "diagram" && !activeView;
  const notifiedMissingViewRef = useRef<string | null>(null);
  useEffect(() => {
    if (!viewMissing || !pluginsReady) return;
    if (notifiedMissingViewRef.current === viewMode) return;
    notifiedMissingViewRef.current = viewMode;
    addPluginLoadNotice(`View "${viewMode}" is not available — the Pro plugin is not loaded.`);
    setViewMode(defaultViewForSection("spec"));
  }, [viewMissing, pluginsReady, viewMode, setViewMode]);

  // ── Render ─────────────────────────────────────────────────────

  if (!connected && !error) {
    return (
      <>
        <Head>
          <title>Spec Editor</title>
          <style>{`@keyframes spin{to{transform:rotate(360deg)}}*,:before,:after{box-sizing:border-box;margin:0;padding:0}body{background:var(--bg);color:var(--text);font-family:var(--font)}`}</style>
        </Head>
        <main className="app">
          <LoadingState message="Connecting to MCP server..." />
        </main>
      </>
    );
  }

  return (
    <>
      <Head>
        <title>Spec Editor</title>
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <style>{`@keyframes spin{to{transform:rotate(360deg)}}*,:before,:after{box-sizing:border-box;margin:0;padding:0}body{background:var(--bg);color:var(--text);font-family:var(--font)}`}</style>
      </Head>

      <main className="app app-layout" data-spec-id="SCR-006">
        {error && (
          <div className="error-banner">
            <p>{error}</p>
          </div>
        )}

        {/* ── Row 1: app bar — UX audit fix (2026-09-20): the sidebar
            toggle + primary section navigation sit on the left, the centre
            is deliberately empty, and the action buttons on the right are
            ALWAYS rendered in this fixed order, at fixed pixel positions
            across every view — never hidden, never reordered
            (disable-with-tooltip instead, same as `EditToolbar`'s "＋ New
            element" already does when `write_element` isn't available).
            `EditToolbar` is the shell's own, fixed first; any Pro header
            action (`registerHeaderAction` — a plugin-provided action
            today) is appended after it, in registration order. ────────── */}
        <div className="appbar">
          <div className="appbar-left">
            {!isVscodeWebView && (
              <button
                className={`toolbar-btn ${sidebarVisible ? "active" : ""}`}
                onClick={() => setSidebarVisible(!sidebarVisible)}
                data-tip="Toggle the left panel."
              >
                ☰ Sidebar
              </button>
            )}
            <SectionTabs value={sidebarTab} onChange={handleSectionChange} />
          </div>

          <div className="appbar-center" />

          <div className="appbar-actions">
            {/* Task 9.6: create/validate/export from the web UI. */}
            <div className="edit-toolbar-wrap" data-spec-id="WID-023">
              <EditToolbar
                defaultAspect={diagramAspect ?? undefined}
                onCreated={handleElementCreated}
                onValidate={() => setBottomTab("validation")}
                onExport={() => {}}
              />
            </div>

            {headerActions.map((HeaderAction, i) => (
              <HeaderAction key={i} />
            ))}
          </div>
        </div>

        {/* ── Row 2: view bar — the active section's own sub-view tabs
            (left, never another section's), that view's own tools (right
            of a divider; Diagram's own aspect/diagram-type chips, plus any
            registered `tools`/cross-view tools for the active view), and a
            fixed-width status slot on the right for the "diagram outdated"
            control so it never shifts anything else. Overflow inside the
            tools slot scrolls horizontally instead of wrapping to a second
            line — see globals.css's `.viewbar-tools`. */}
        <div className="viewbar">
          <div className="viewbar-left">
            <SubViewTabs section={sidebarTab} value={viewMode} onChange={setViewMode} />
          </div>

          <div className="viewbar-divider" />

          <div className="viewbar-tools">
            {viewMode === "diagram" && (
              <>
                {/* Aspect chips — owner decision (2026-09-20) #1: with the
                    sidebar open, the Spec tree's own aspect headers are
                    the aspect selector instead (never duplicated); the
                    chips only come back once the sidebar is collapsed,
                    and appear before the diagram-type chips. */}
                {!sidebarVisible && (
                  <div className="aspect-chips" data-spec-id="WID-001">
                    {aspects.map((a) => (
                      <button
                        key={a}
                        className={`chip ${diagramAspect === a ? "active" : ""}`}
                        onClick={() => handleSelectAspect(a)}
                        data-tip="Show this aspect on the diagram."
                      >
                        {a.replace(/_/g, " ")}
                      </button>
                    ))}
                  </div>
                )}

                {/* Diagram type selector (Diagram mode only). */}
                <div className="diagram-types" data-spec-id="WID-002">
                  {diagramTypes
                    .filter((dt) => {
                      if (validTypes.size === 0) return !dt.aspect || dt.aspect === diagramAspect;
                      return validTypes.has(dt.name) && (!dt.aspect || dt.aspect === diagramAspect);
                    })
                    .map((dt) => (
                      <button
                        key={dt.name}
                        className={`chip chip-type ${activeDiagramType === dt.name ? "active" : ""}`}
                        onClick={() => setActiveDiagramType(dt.name)}
                        data-tip={dt.tip}
                      >
                        {dt.label}
                      </button>
                    ))}
                </div>
              </>
            )}

            {/* The active view's own static `tools` (registered alongside
                its `component`) ... */}
            {ActiveViewTools && <ActiveViewTools {...viewProps} />}
            {/* ... plus anything a plugin cross-attached to THIS view id
                via `registerViewTools` (Pro's "⟲ Reengineer from code…" on
                Diagram/Trace, in particular — see `shell/types.ts`'s
                `ViewToolsRegistration` doc comment). */}
            {crossViewTools.map((Tool, i) => (
              <Tool key={i} {...viewProps} />
            ))}
          </div>

          <div className="viewbar-status">
            {/* Dirty indicator — Diagram only (the thing it's telling you
                is outdated is the diagram itself). */}
            {viewMode === "diagram" && dirty && (
              <button
                className="toolbar-btn toolbar-btn-action"
                onClick={() => {
                  setRefreshKey((k) => k + 1);
                  setDirty(false);
                }}
                data-tip="Diagram is outdated — click to refresh it with the latest elements."
              >
                🔄 Update
              </button>
            )}
          </div>
        </div>

        {/* ── Main content: Sidebar | Diagram | Detail ─────── */}
        <div className="main-content">
          {/* Left panel: Sidebar (Spec / Agents / Ops — task 9.1) */}
          {sidebarVisible && (
            <div className="panel-left" style={{ width: panelLeft.width }}>
              <Sidebar
                viewMode={viewMode}
                selectedElementId={selectedElementId}
                onSelectReqsElement={handleElementSelect}
                focusAspect={diagramAspect}
                aspectOrder={aspects}
                onSelectAspect={handleSelectAspect}
                onNavigate={(id, mode) => {
                  setSelectedElementId(id);
                  setViewMode(mode);
                }}
              />
              {/* Owner decision #3: drag to resize, double-click to reset. */}
              <div
                className={`panel-resizer${panelLeft.isDragging ? " panel-resizer--active" : ""}`}
                onPointerDown={panelLeft.handleProps.onPointerDown}
                onDoubleClick={panelLeft.handleProps.onDoubleClick}
                data-testid="panel-left-resizer"
                data-tip="Drag to resize; double-click to reset."
              />
            </div>
          )}

          {/* Center: Diagram (Mermaid, special-cased — see
              `shell/specSection.ts`'s doc comment for why) or the active
              view's registered `component` (Trace map and every Pro
              view alike). */}
          <div className="panel-center">
            {viewMode === "diagram" ? (
              <div className="diagram-area" data-testid="view-diagram">
                {activeDiagramType === "kanban" && diagramAspect ? (
                  <iframe
                    src="http://localhost:3001/boards/1812454409947317260"
                    style={{ width: "100%", height: "100%", border: "none", borderRadius: "8px" }}
                    title="Planka Kanban Board"
                  />
                ) : diagramAspect ? (
                  // Task 9.1/9.3: single click selects + opens the detail
                  // panel (`handleNodeClick`, no drill-down); double click
                  // drills down via `onDrillDown`/`onDrillUp`, which move
                  // `nodePath` the same way the aspect chips and
                  // `handleElementSelect` (tree/deep-link selection)
                  // already do. `selectedId` highlights the currently
                  // selected element's node in the rendered SVG.
                  <MermaidDiagram
                    key={refreshKey}
                    aspect={diagramAspect}
                    diagramType={activeDiagramType}
                    nodePath={nodePath}
                    filterRelation={initFilterRelation}
                    onNodeClick={handleNodeClick}
                    onDrillDown={setNodePath}
                    onDrillUp={() => setNodePath(null)}
                    selectedId={selectedElementId}
                  />
                ) : (
                  <div className="empty-state">
                    <p>
                      Select an aspect above to generate a diagram, or click an
                      element in the tree.
                    </p>
                  </div>
                )}
              </div>
            ) : ActiveViewComponent ? (
              <ActiveViewComponent {...viewProps} />
            ) : (
              // Fix (view-registration race, 2026-09-20 acceptance): never
              // silently substitute Diagram here — this neutral, always-
              // present placeholder renders for as long as `viewMode`
              // isn't registered yet, and disappears the instant it is
              // (`activeView` above is reactive) or once the "not
              // available, falling back" effect above redirects away.
              <div className="empty-state" data-testid="view-pending">
                <p>Loading view…</p>
              </div>
            )}
          </div>

          {/* Right panel: Element Detail — only for views with no inspector
              of their own (see `viewHasOwnInspector`); `showDetail` itself
              stays untouched so this panel comes right back when the user
              returns to Diagram or another OSS/Pro view that relies on it. */}
          {showDetail && selectedElementId && !viewHasOwnInspector(viewMode) && (
            <div className="panel-right" style={{ width: panelRight.width }}>
              {/* Owner decision #3: drag to resize, double-click to reset. */}
              <div
                className={`panel-resizer${panelRight.isDragging ? " panel-resizer--active" : ""}`}
                onPointerDown={panelRight.handleProps.onPointerDown}
                onDoubleClick={panelRight.handleProps.onDoubleClick}
                data-testid="panel-right-resizer"
                data-tip="Drag to resize; double-click to reset."
              />
              <div className="panel-header">
                <span className="panel-header-title">Element Detail</span>
                <button
                  className="panel-close"
                  onClick={() => setShowDetail(false)}
                  data-tip="Close the Element Detail panel."
                >
                  ✕
                </button>
              </div>
              <ElementDetail
                key={selectedElementId}
                elementId={selectedElementId}
                onNavigate={handleDetailNavigate}
                onChanged={handleElementChanged}
              />
            </div>
          )}
        </div>

        {/* ── Bottom panel: Metrics / Validation ──────────── */}
        <div className="bottom-panel">
          <div className="bottom-tabs" data-spec-id="WID-003">
            <button
              className={`bottom-tab ${bottomTab === "metrics" ? "active" : ""}`}
              onClick={() => setBottomTab("metrics")}
              data-tip="Show project-wide metrics: element count, coverage, orphans, cross-links."
            >
              📊 Metrics
            </button>
            <button
              className={`bottom-tab ${bottomTab === "validation" ? "active" : ""}`}
              onClick={() => setBottomTab("validation")}
              data-tip="Show the validation panel with the spec's errors and warnings."
            >
              ✅ Validation
            </button>
            <button
              className="bottom-tab-toggle"
              onClick={() => {
                const panel = document.querySelector(".bottom-panel");
                panel?.classList.toggle("collapsed");
              }}
              data-tip="Collapse or expand the bottom panel."
            >
              ▼
            </button>
          </div>

          <div className="bottom-panel-content">
            {bottomTab === "metrics" && (
              <div className="metrics-inline">
                {metricsError && (
                  <p className="metrics-error-note">
                    ⚠️ Metrics unavailable: {metricsError}
                  </p>
                )}
                {!metricsError && !fm.loaded && (
                  <p className="metrics-error-note">
                    Metrics not loaded yet.
                  </p>
                )}
                <div className="metrics-grid">
                  <div className="metric-card">
                    <span className="metric-value">{fm.elements}</span>
                    <span className="metric-label">Elements</span>
                  </div>
                  <div className="metric-card">
                    <span className="metric-value">{fm.aspects}</span>
                    <span className="metric-label">Aspects</span>
                  </div>
                  <div className="metric-card">
                    <span
                      className="metric-value"
                      style={
                        fm.loaded
                          ? {
                              color:
                                fm.coveragePct >= 80
                                  ? "var(--success)"
                                  : "var(--warning)",
                            }
                          : undefined
                      }
                    >
                      {fm.coverage}
                    </span>
                    <span className="metric-label">Coverage</span>
                  </div>
                  <div className="metric-card">
                    <span
                      className="metric-value"
                      style={
                        fm.loaded
                          ? {
                              color:
                                fm.orphanCount === 0
                                  ? "var(--success)"
                                  : "var(--error)",
                            }
                          : undefined
                      }
                    >
                      {fm.orphans}
                    </span>
                    <span className="metric-label">Orphans</span>
                  </div>
                  <div className="metric-card">
                    <span className="metric-value">{fm.crossLinks}</span>
                    <span className="metric-label">Cross-links</span>
                  </div>
                </div>
              </div>
            )}
            {bottomTab === "validation" && <ValidationPanel />}
          </div>
        </div>
      </main>
    </>
  );
}
