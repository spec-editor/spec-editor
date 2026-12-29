"use client";

import { loadDiagramCatalog } from "@/graph/diagramCatalog";
import { hideTooltip } from "@/components/Tooltip";
import { useState, useEffect, useMemo, useCallback, useRef } from "react";
import Head from "next/head";
import { useMcp } from "@/mcp/McpContext";
import { RunTextLog } from "@/views/element/RunTextLog";
import { ElementRuntimeText } from "@/views/element/ElementRuntimeText";
import { AspectDashboard } from "@/views/element/AspectDashboard";
import { useSseEvents, type JournalSseEvent } from "@/mcp/useSseEvents";
import { fetchElementTree, invalidateElementList, invalidateElementListAfterLoad } from "@/mcp/elementList";
import { journalReloadChannel } from "@/mcp/journalReloadChannel";
import { elementUpdateChannel } from "@/mcp/elementUpdateChannel";
import { ViewCard } from "@/components/ViewCard";
import { StandBanner } from "@/components/StandBanner";
import { ArchiveSourcesNotice } from "@/components/ArchiveSourcesNotice";
import { OssFeedbackWidget } from "@/components/OssFeedbackWidget";
import { MermaidDiagram } from "@/components/MermaidDiagram";
import { ElementDetail } from "@/components/ElementDetail";
import { DynamicSidePanel } from "@/views/element/DynamicSidePanel";
import { ElementViewQuietLine } from "@/views/element/ElementViewQuietLine";
import { LineagePanel } from "@/views/element/LineagePanel";
import { CriterionPanel } from "@/views/element/CriterionPanel";
import { LineageDialog } from "@/components/LineageDialog";
import { DetailReportRouter } from "@/components/reports/DetailReportRouter";
import { DetailReportHeaderHost } from "@/components/reports/DetailReportShell";
import {
  reportForMetricCard,
  type DetailReportId,
  type MetricCardId,
} from "@/reports/metricReportRouting";
import { pushReportHistoryEntry } from "@/reports/reportHistory";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { EditToolbar } from "@/components/edit/EditToolbar";
import { PipelineIndicator } from "@/components/AppBar/PipelineIndicator";
import { SidebarDrawerToggle } from "@/components/AppBar/SidebarDrawerToggle";
import { PageContent } from "@/components/PageContent";
import { ThemeSwitch } from "@/components/AppBar/ThemeSwitch";
import { PublishAction } from "@/components/AppBar/PublishAction";
import { isUnauthorizedView } from "@/shell/unauthorizedView";
import { useCapabilityFeature } from "@/shell/capabilities";
import {
  TeamPresenceBar,
  configure_team_host_session,
  create_initial_follow_state,
  create_team_websocket_transport,
  get_team_host_session,
  is_hosted_published_viewer,
  reset_team_host_session,
  subscribe_team_host_session,
  toggle_follow_participant,
  type FollowState,
  type FollowTargetSnapshot,
  type TeamSocketTransport,
} from "@/components/TeamPresenceBar";
import { HeaderActions } from "@/components/AppBar/UpdateAvailable";
import { ShellToolsMenu } from "@/components/AppBar/ShellToolsMenu";
import {
  allAxisViews,
  axisOfView,
  defaultViewForSection,
  sectionOfView,
  saveViewMode,
  loadViewMode,
  type MediaAxis,
  type TimeAxis,
  type ViewMode,
} from "@/components/ViewSwitcher";
import { parseDeepLinkParams } from "@/routing/deeplink";
import {
  viewStateFromUrl,
  resolveView,
  resolveViewFromAxisParams,
  viewStateToUrl,
} from "@/views/element/elementViewUrl";
import { readTreeFilterStateFromUrl } from "@/components/sidebar/treeFilterUrl";
import { viewHasOwnInspector } from "@/views/inspectorPolicy";
import { AxisMatrix } from "@/components/AxisMatrix";
import { ViewQuestionLine } from "@/components/ViewQuestionLine";
import { useOwnerInboxItems } from "@/shell/ownerInboxSelector";
import { ProjectTicker } from "@/components/AppBar/ProjectTicker";
import { Sidebar } from "@/components/sidebar/Sidebar";
import { useResizable } from "@/layout/useResizable";
import { RightDetailPanel, RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { useSelection } from "@/shell/selection";
// The sections' views render inside this page's SCR-006 root; `_app.tsx` calls
// their register functions, these imports make that containment explicit.
import "@/shell/specSection";
import "@/shell/timelineSection";
import "@/shell/ownerInboxSection";
import { findView, replacementOfView, useFindView, useHeaderActions, useRegisteredSections, useViewTools } from "@/shell/registry";
import { pluginsState, usePluginsReady } from "@/shell/pluginLoader";
import type { ViewComponentProps } from "@/shell/types";
import { PluginViewBoundary } from "@/shell/PluginViewBoundary";

interface MethodologyResult {
  name?: string;
  project_name?: string;
  project_logo?: string;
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

// @implements REQ-517
export default function Home() {
  const mcp = useMcp();
  const [ticker, setTicker] = useState<{ name: string; logo?: string } | null>(null);
  const [connected, setConnected] = useState(false);
  // CON-020: the app shell's own "connecting" wait is finite too — the
  // retry button of its `LoadingState` bumps this, re-running the
  // initialization effect below in place instead of asking for a reload.
  const [connectNonce, setConnectNonce] = useState(0);
  const retryConnect = useCallback(() => setConnectNonce((n) => n + 1), []);
  const [diagramAspect, setDiagramAspect] = useState<string | null>(null);
  const [nodePath, setNodePath] = useState<string | null>(null);
  // Phase 11.3a: the selected element + current view live in the shared
  // `shell/selection.ts` store — not local `useState` — so a plugin-
  // registered header action/view tool/sidebar tree (none of which get a
  // bespoke callback prop from this component) can read/change them too.
  // See that module's doc comment.
  const { selectedId: selectedElementId, viewMode, selectElement: setSelectedElementId, setViewMode } =
    useSelection();
  // COM-510: the observation window of the selected element's run-time
  // view, kept in the page address alongside `element`/`time`/`media` —
  // see the URL-sync effect below and `views/element/elementViewUrl.ts`.
  const [observationWindow, setObservationWindow] = useState<string>(
    () => (typeof window === "undefined" ? "24h" : viewStateFromUrl(window).window),
  );
  const requestedAxisRef = useRef<{ viewMode: ViewMode; timeAxis: TimeAxis; mediaAxis: MediaAxis; applied: boolean } | null>(null);
  const [unauthorizedView, setUnauthorizedView] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [aspects, setAspects] = useState<string[]>([]);
  const [aspectDefaults, setAspectDefaults] = useState<Record<string, string>>(
    {},
  );
  const [activeDiagramType, setActiveDiagramType] = useState<string>("graph");
  const [validTypes, setValidTypes] = useState<Set<string>>(new Set());
  const [dirty, setDirty] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [showDetail, setShowDetail] = useState(false);
  const [sidebarVisible, setSidebarVisible] = useState(() =>
    typeof window === "undefined" || !window.matchMedia("(max-width: 900px)").matches,
  );
  const sidebarToggleRef = useRef<HTMLButtonElement>(null);
  const closeSidebar = useCallback(() => {
    setSidebarVisible(false);
    requestAnimationFrame(() => sidebarToggleRef.current?.focus());
  }, []);
  // CON-133: the drawer backdrop exists only while the sidebar is a drawer (<= 900px).
  // @implements REQ-517 — track tablet/compact width (<= 1199px) so side panels never
  // stack and crush or overlap the main view across every web UI screen.
  const [drawerMode, setDrawerMode] = useState(false);
  const [compactLayout, setCompactLayout] = useState(false);
  const tabletUiEnabled = useCapabilityFeature("tablet-ui", false);
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 900px)");
    const compactMq = window.matchMedia("(max-width: 1199px)");
    const sync = () => setDrawerMode(mq.matches);
    const syncCompact = () => setCompactLayout(compactMq.matches);
    sync();
    syncCompact();
    mq.addEventListener("change", sync);
    compactMq.addEventListener("change", syncCompact);
    return () => {
      mq.removeEventListener("change", sync);
      compactMq.removeEventListener("change", syncCompact);
    };
  }, []);
  useEffect(() => {
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && window.matchMedia("(max-width: 900px)").matches && sidebarVisible) {
        closeSidebar();
      }
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [sidebarVisible, closeSidebar]);
  const closeDetail = useCallback(() => setShowDetail(false), []);
  // SCR-008 AC-3: the coverage heatmap's per-aspect cells push a one-shot
  // filter request down into the Spec tree (`ElementTree`'s `filterRequest`
  // prop, via `Sidebar`) — a new object on every click, so the same cell can
  // be clicked twice in a row and still re-apply.
  const [treeFilterRequest, setTreeFilterRequest] = useState<{
    unlinkedOnly: boolean;
    onlyThisAspect: boolean;
  } | null>(null);
  // WID-062: the element the Lineage Dialog is currently open for — opened
  // from either entry point (`ElementTree`'s per-row action, `ElementDetail`'s
  // own button) via `handleOpenLineage`. `key={lineageRootId}` on the dialog
  // below means a new invocation (even for the same id, once closed) always
  // starts a fresh session with an empty back stack.
  const [lineageRootId, setLineageRootId] = useState<string | null>(null);
  const handleOpenLineage = useCallback((id: string) => {
    setLineageRootId(id);
  }, []);

  // ── CON-013/CON-014: metric card → detail report routing ────────────
  // `activeReport` replaces the design × text dashboard (`AspectDashboard`,
  // which carries the validation & metrics content) with the matching report (`reportForMetricCard`) while it's set; `null` shows
  // the dashboard as usual. `openedReportCardId` remembers which card was
  // activated purely so "Back" can restore keyboard focus to it (CON-014).
  const [activeReport, setActiveReport] = useState<DetailReportId | null>(null);
  const [reportHeaderHost, setReportHeaderHost] = useState<HTMLDivElement | null>(null);
  const [openedReportCardId, setOpenedReportCardId] = useState<MetricCardId | null>(null);
  // CON-014: the card whose focus still has to be restored once the
  // dashboard is back on screen — handed to `AspectDashboard` as
  // `focusCardId` and cleared again through `onCardFocusRestored`.
  const [focusCardOnReturn, setFocusCardOnReturn] = useState<MetricCardId | null>(null);
  // CON-013: the aspect chip filter active on SCR-006 at the moment the
  // report was opened, handed to `DetailReportRouter` so every report's data
  // query is scoped by it. Snapshotted (not read live off `diagramAspect`)
  // for the same reason as `dashboardFilterBeforeReport` below — a
  // drill-down navigation inside the open report must not rescope it.
  const [reportAspectFilter, setReportAspectFilter] = useState<string | null>(null);
  // CON-014: the aspect chip / diagram type the dashboard was showing right
  // before a report was opened. A report row's own "navigate" action
  // (`handleElementSelect`, below) drives the diagram to the clicked
  // element's aspect while the report is open — snapshotting here means
  // "Back" can undo that drift and land the user exactly where they left
  // the dashboard, not wherever the last drill-down happened to take them.
  const dashboardFilterBeforeReport = useRef<{ diagramAspect: string | null; activeDiagramType: string } | null>(null);

  const handleOpenReport = useCallback((cardId: MetricCardId) => {
    dashboardFilterBeforeReport.current = { diagramAspect, activeDiagramType };
    setReportAspectFilter(diagramAspect);
    setOpenedReportCardId(cardId);
    const reportId = reportForMetricCard(cardId);
    // CON-014: one history entry per drill-down, so the plain browser/webview
    // back gesture has something to pop — the `popstate` effect below turns
    // that pop into the same return the "Back" control performs.
    pushReportHistoryEntry(reportId);
    setActiveReport(reportId);
  }, [diagramAspect, activeDiagramType]);

  /**
   * The single return path from a detail report to the Metrics Dashboard —
   * both `BackToDashboard` and the plain browser/webview back gesture
   * (`popstate`, below) land here, so the restore logic exists exactly once.
   *
   * @implements CON-014 — restores the dashboard as it was before the
   * drill-down: metric cards shown (the dashboard always opens on them), the
   * snapshotted aspect filter and diagram type, and keyboard focus back on
   * the metric card that was activated (`focusCardOnReturn`).
   */
  const handleCloseReport = useCallback(() => {
    setActiveReport(null);
    const restore = dashboardFilterBeforeReport.current;
    dashboardFilterBeforeReport.current = null;
    if (restore) {
      setDiagramAspect(restore.diagramAspect);
      setActiveDiagramType(restore.activeDiagramType);
    }
    setOpenedReportCardId(null);
    setReportAspectFilter(null);
    // The card isn't back in the DOM until the dashboard remounts (and
    // has its metrics), so the focus restore is only *requested* here and
    // performed by the card itself once it renders.
    setFocusCardOnReturn(openedReportCardId);
  }, [openedReportCardId]);

  // CON-014: keyboard focus goes back to the metric card that opened the
  // report. The shell only names the card (`focusCardId`); the focusing
  // itself happens in the dashboard, on that card's own ref, once the
  // dashboard is restored and the card is actually rendered — so neither
  // return path (the "Back" control or a `popstate`, whose React updates are
  // not flushed by the time the handler returns) can focus too early, and a
  // dashboard that mounts with no pending request never steals focus.
  const handleCardFocusRestored = useCallback(() => setFocusCardOnReturn(null), []);

  // CON-014: the browser/webview back gesture returns to the dashboard too.
  // `BackToDashboard` routes through `history.back()` as well, so both
  // gestures land here and the restore logic exists exactly once.
  useEffect(() => {
    if (!activeReport || typeof window === "undefined") return;
    const onPopState = () => handleCloseReport();
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [activeReport, handleCloseReport]);

  // ── Owner decision (2026-09-20) #3: resizable side panels ───────────
  // `.panel-left` (the sidebar) and `.panel-right` (Element Detail) each
  // get their own drag handle + persisted width; `.panel-center` keeps
  // `min-width: 0` in `globals.css` so it's the one that actually shrinks.
  // @implements REQ-517 — at tablet widths (<= 1199px) cap the permanent sidebar so
  // a wide persisted desktop width cannot squeeze or overlap the main column.
  const panelLeft = useResizable({
    storageKey: "specEditor.panelLeftWidth",
    defaultWidth: 320,
    min: 180,
    max: () => (typeof window !== "undefined" && window.innerWidth <= 1199 ? Math.min(360, Math.floor(window.innerWidth * 0.35)) : 560),
    grow: "right",
  });


  // @implements REQ-193 — the root always opens Inbox. Named views and
  // axis addresses still restore their selected tab on reload.
  useEffect(() => {
    if (isUnauthorizedView()) {
      setUnauthorizedView(true);
      setViewMode("atlas");
      return;
    }
    const link = parseDeepLinkParams(window.location.search);
    const axes = viewStateFromUrl(window);
    setViewMode(link.viewMode || link.elementId || axes.timeAxis || axes.mediaAxis ? loadViewMode() : "inbox");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // @implements COM-1530 — a view open when a plugin replaces it (the core Trace on design × image
  // once the atlas registers) moves to the view that replaced it instead of falling back elsewhere.
  const registeredSections = useRegisteredSections();
  useEffect(() => {
    if (unauthorizedView) {
      if (viewMode !== "atlas") setViewMode("atlas");
      return;
    }
    const next = replacementOfView(viewMode);
    if (next !== viewMode) setViewMode(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [registeredSections, viewMode, unauthorizedView]);

  // @implements COM-510 @implements REQ-178 — Back/Forward restores the view named by `?view=` (Traces ↔ Model).
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onPop = () => {
      const view = new URLSearchParams(window.location.search).get("view");
      if (view && view !== viewMode && findView(view)) setViewMode(view);
      const axes = viewStateFromUrl(window);
      if (!view && !axes.elementId && !axes.timeAxis && !axes.mediaAxis) {
        requestedAxisRef.current = null;
        setSelectedElementId(null);
        setViewMode("inbox");
        return;
      }
      // @implements COM-1837 — restore_from_history: element, axes and window come back from the URL.
      if (axes.elementId !== selectedElementId) setSelectedElementId(axes.elementId);
      setObservationWindow(axes.window);
      if (!view) {
        const next = resolveViewFromAxisParams(axes, viewMode);
        if (next && next !== viewMode) setViewMode(next);
      }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [viewMode, selectedElementId]);

  // @implements WID-040 — the first pass still holds the store's default, not
  // the persisted view: saving it would clobber the tab a reload must restore.
  const viewModeRestoredRef = useRef(false);
  useEffect(() => {
    if (!viewModeRestoredRef.current) {
      viewModeRestoredRef.current = true;
      return;
    }
    saveViewMode(viewMode);
  }, [viewMode]);

  // @implements COM-510 — the global Inbox is shown only while nothing is selected or when
  // it was requested explicitly (the app-bar badge, `?view=inbox`); selecting
  // an element otherwise opens that element's own default view.
  const inboxExplicitRef = useRef(false);
  // @implements REQ-193 — derive this from the active route. A separate
  // flag missed the root route and could render Run log under an Inbox URL.
  const inboxRequested = sectionOfView(viewMode) === "inbox";
  // @implements CON-087 — while a `?view=` link is being resolved to its own
  // time x media pair, no view is rendered: only the loading state shows.
  const [linkPending, setLinkPending] = useState(true);
  useEffect(() => {
    if (!selectedElementId) return;
    if (inboxExplicitRef.current) {
      inboxExplicitRef.current = false;
      return;
    }
    // The Inbox is its own inspector: a row picked there keeps the view.
    if (sectionOfView(viewMode) === "inbox" && !viewHasOwnInspector(viewMode)) setViewMode(defaultViewForSection("spec"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedElementId]);

  // @implements STE-025 — an Inbox question id (Q-…) is not an element of any
  // element view: never carry it into Element detail.
  useEffect(() => {
    if (selectedElementId && /^Q-/.test(selectedElementId) && sectionOfView(viewMode) !== "inbox") {
      setSelectedElementId(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedElementId, viewMode]);

  useEffect(() => {
    saveStoredDiagramAspect(diagramAspect);
  }, [diagramAspect]);

  // ── Deep link: `?element=<id>` (→ just select it) / `?view=<mode>`
  // (task 9.1, → switch view, independently of `?element=`). Applied once
  // on load, same way the VSCode/JetBrains bridge's INITIAL_ELEMENT is —
  // see below. ───────────────────────────────────────────────────────────
  useEffect(() => {
    if (typeof window === "undefined") return;
    let cancelled = false;
    // Parsed once: the URL-sync effect below rewrites the address while a
    // pending cell waits for plugins, so a re-apply must not re-read it.
    const { viewMode: linkViewMode, elementId } = parseDeepLinkParams(window.location.search);
    // COM-510: `?time=&media=&window=` — independent of `?view=` above;
    // when present, resolve them against the CURRENT view mode (the one
    // `?view=` just set, if any, else whatever was already loaded) into a
    // concrete view id.
    const axisState = viewStateFromUrl(window);
    setObservationWindow(axisState.window);
    const apply = () => {
    try {
    // @implements COM-669 — a cell with no registered view is pending while
    // plugins load: keep the requested pair in the address (no view id
    // matches the empty one) and re-resolve once loading has finished.
    // @implements COM-464 — `?time=run&media=dynamic` reaches the Timeline,
    // whose loader batches the journal reads, instead of the run × text board.
    const fromView = linkViewMode ?? (elementId || axisState.timeAxis || axisState.mediaAxis ? loadViewMode() : "inbox");
    // @implements WID-012, CON-087 — a `?view=` registered on another time x media pair
    // switches to that view's own pair: the stale `time`/`media` params of the
    // address yield to it (and are rewritten by the URL-sync effect), while
    // `element` and the other params stay.
    const viewIsRegistered = !!linkViewMode && allAxisViews().some((v) => v.id === linkViewMode);
    const effectiveAxis = viewIsRegistered ? { ...axisState, timeAxis: null, mediaAxis: null } : axisState;
    // Until plugins settle, a `?view=` not yet registered may belong to another
    // pair: stay pending rather than render the requested pair's own view.
    const resolved =
      linkViewMode && !viewIsRegistered && pluginsState.status !== "ready"
        ? "pending"
        : resolveView(effectiveAxis, fromView, pluginsState.status !== "ready");
    if (resolved === "pending") {
      const cur = axisOfView(allAxisViews(), fromView);
      requestedAxisRef.current = {
        viewMode: "",
        timeAxis: axisState.timeAxis ?? cur.timeAxis,
        mediaAxis: axisState.mediaAxis ?? cur.mediaAxis,
        applied: false,
      };
      void pluginsState.ready.then(() => {
        if (!cancelled) apply();
      });
      return;
    }
    requestedAxisRef.current = null;
    const axisViewMode = resolved;
    if (!elementId && !linkViewMode && !axisViewMode) {
      setSelectedElementId(null);
      setViewMode("inbox");
      return;
    }
    if (elementId) {
      const requestedView = axisViewMode ?? linkViewMode;
      if (requestedView && sectionOfView(requestedView) === "inbox") inboxExplicitRef.current = true;
      setSelectedElementId(elementId);
      // @implements WID-116, CON-157 — Report links open the selected element's card beside the table.
      // Deep-linking a model element on Inbox (`?view=inbox&element=SRC-5025`, non-`Q-*`) also opens
      // the Element Detail right panel so the element card is visible alongside the Inbox view.
      const isInboxModelElement =
        Boolean(requestedView && sectionOfView(requestedView) === "inbox") &&
        Boolean(elementId && !elementId.startsWith("Q-") && /^[A-Z]{2,5}(?:-[A-Z0-9]+)*-\d+$/.test(elementId));
      if (requestedView === "report" || isInboxModelElement) setShowDetail(true);
    }
    if (axisViewMode) {
      // An axis pair with no exact view resolves to the nearest one; keep the
      // requested pair in the address until the view changes (COM-510).
      const cur = axisOfView(allAxisViews(), axisViewMode);
      requestedAxisRef.current = {
        viewMode: axisViewMode,
        timeAxis: axisState.timeAxis ?? cur.timeAxis,
        mediaAxis: axisState.mediaAxis ?? cur.mediaAxis,
        applied: false,
      };
      setViewMode(axisViewMode);
    } else if (linkViewMode) {
      // Views with their own built-in inspector (any `?view=` target)
      // render it directly off `selectedId` — showing the generic outer
      // "Element Detail" panel too would just duplicate it side by side.
      setViewMode(linkViewMode);
    }
    if (!linkViewMode && !axisViewMode && elementId) {
      // `?element=` alone leaves the view mode untouched — most commonly
      // the default "diagram" view, whose only detail panel *is* this one.
      setShowDetail(true);
    }
    } finally {
      // A cell still waiting for plugins re-runs apply() and keeps the
      // loading state until then.
      if (requestedAxisRef.current?.applied !== false || requestedAxisRef.current.viewMode !== "") setLinkPending(false);
    }
    };
    apply();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // COM-510: keep the page address in sync with the selected element, its
  // view's time/media axis, and the observation window — a copied link
  // reproduces the same view. `replaceState` (inside `viewStateToUrl`),
  // not push: an axis/window/element change refines the current place.
  useEffect(() => {
    if (typeof window === "undefined" || linkPending) return;
    const req = requestedAxisRef.current;
    if (req && req.viewMode === viewMode) req.applied = true;
    // The first pass still sees the pre-link view mode; only drop the
    // requested pair once the resolved view was shown and then left.
    else if (req?.applied) requestedAxisRef.current = null;
    const axis = requestedAxisRef.current ?? undefined;
    viewStateToUrl({ elementId: selectedElementId, viewMode, window: observationWindow, axis }, window);
  }, [selectedElementId, viewMode, observationWindow, linkPending]);

  // @implements COM-510 — render_view: an empty-state link opens another time x media
  // combination of the selected element (resolved to a registered view).
  const openAxisCombination = (time: "design-time" | "run-time", media: "text" | "image" | "dynamic") => {
    const next = resolveViewFromAxisParams(
      { elementId: selectedElementId, timeAxis: time === "run-time" ? "run" : "design", mediaAxis: media, window: observationWindow },
      viewMode,
    );
    if (next) setViewMode(next);
  };

  // @implements STE-019
  const diagramTypes: { name: string; label: string; tip: string; aspect?: string }[] = loadDiagramCatalog().map((t) => ({ name: t.id, label: t.label, tip: t.tip }));

  // Read initial element and filters from VSCode/JetBrains bridge
  const win = typeof window !== "undefined" ? (window as any) : null;
  const initElement = win?.INITIAL_ELEMENT || null;
  const initFilterRelation = win?.FILTER_RELATION || null;

  // ── SSE real-time updates ──────────────────────────────────────

  // Twin of `onElementUpdated`'s `setDirty(true)` below, driven by the
  // journal-tailed `element/*` events instead (src/mcp/sse_journal.py) —
  // covers a not-yet-listed element (e.g. a new SRC-* a plugin just
  // created) that direct `element_updated` calls might not reach.
  // COM-395/COM-396: journal events are fed into the page's single
  // coalesced reload channel instead of triggering a reload per event —
  // this subscription only runs (debounced, one cycle at a time) when the
  // channel decides an "elements"-dependent cycle is due.
  useEffect(() => {
    return journalReloadChannel.subscribe(["elements"], () => {
      // @implements REQ-099 — a pipeline write during the load keeps the load's list.
      invalidateElementListAfterLoad(mcp);
      setDirty(true);
    });
  }, [mcp]);

  // REQ-038: the shared element list (`mcp/elementList.ts`) is cached for
  // the page load, so every handler that learns the model changed also
  // drops that cache — otherwise the refreshes below would re-render from
  // the pre-change list.
  useSseEvents({
    onElementUpdated: useCallback((data: { source?: string }) => {
      if (data.source === "journal") invalidateElementListAfterLoad(mcp);
      else invalidateElementList();
      setDirty(true);
    }, [mcp]),
    onProjectSwitched: useCallback(() => {
      invalidateElementList();
      setRefreshKey((k) => k + 1);
    }, []),
    onJournalEvent: useCallback((data: JournalSseEvent) => {
      journalReloadChannel.notify(data);
      elementUpdateChannel.apply_journal_event(data);
    }, []),
  });

  // ── VSCode/JetBrains bridge: listen for selectElement messages ─

  useEffect(() => {
  // @implements STE-030
  // @implements STE-031
    if (typeof window === "undefined") return;

    function onMessage(e: MessageEvent) {
      const m = e.data;
      if (!m || m.type !== "specEditor") return;

      if (m.event === "selectElement" && m.elementId) {
        const elId: string = m.elementId;
        if (elId.includes("-") && /^[A-Z]+-/.test(elId)) {
          // Element ID: find its aspect, set as selected
          fetchElementTree<{ elements: any[] }>(mcp)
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
        invalidateElementList();
        setDirty(true);
      } else if (m.event === "projectLoaded") {
        invalidateElementList();
        setRefreshKey((k) => k + 1);
        setDirty(false);
      } else if (m.event === "refreshDiagram") {
        invalidateElementList();
        setRefreshKey((k) => k + 1);
      }
    }

    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [aspects, mcp, setSelectedElementId]);

  // ── Initialization ─────────────────────────────────────────────

  useEffect(() => {
  // @implements STE-015
  // @implements STE-016
    (async () => {
      try {
        await mcp.initialize();
        setConnected(true);
        setError(null);

        // The element list is needed for a deep-linked element id; start
        // it alongside the methodology instead of after it.
        const listPromise =
          initElement && initElement.includes("-")
            ? fetchElementTree<{ elements: any[] }>(mcp)
            : null;
        listPromise?.catch(() => {});
        const method = await mcp.callToolJson<MethodologyResult>(
          "get_methodology",
          {},
        );
        setTicker({ name: method.project_name ?? "", logo: method.project_logo });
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
            const list = await (listPromise ?? fetchElementTree<{ elements: any[] }>(mcp));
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
          // No bridge-provided element — WID-061: a URL-carried "only this
          // aspect" filter (`?onlyAspect=<name>`, a deep link to the Spec
          // tree's WID-061 filters — `components/sidebar/treeFilterUrl.ts`)
          // takes priority over the persisted "last chosen aspect" (task:
          // polish pass P6), so a fresh link (no prior session) lands on
          // the aspect it names rather than whatever was last browsed
          // here. Falls back to the persisted aspect when it's still valid
          // for this methodology, else no aspect at all.
          const urlAspect = typeof window !== "undefined" ? readTreeFilterStateFromUrl(window).aspect : null;
          const storedAspect = loadStoredDiagramAspect();
          if (urlAspect && aspectNames.includes(urlAspect)) {
            firstAspect = urlAspect;
            initialType = defaults[urlAspect] || "graph";
          } else if (storedAspect && aspectNames.includes(storedAspect)) {
            firstAspect = storedAspect;
            initialType = defaults[storedAspect] || "graph";
          } else {
            // @implements CON-033 — no aspect chosen yet means nothing is
            // selected: design × text shows the whole-model dashboard.
            firstAspect = null;
            initialType = "graph";
          }
        }

        setDiagramAspect(firstAspect);
        setActiveDiagramType(initialType);
      } catch (err) {
        // @implements REQ-118 — detail carries the tried URL and HTTP status / network error
        const detail = err instanceof Error ? err.message : String(err);
        setError(`${uiText("appMcpUnavailable")} (${detail})`);
      }
    })();
  }, [mcp, initElement, connectNonce]);

  // Task 9.1/9.3: a single click on a diagram node selects it and opens
  // the detail panel ONLY — it used to also drill down (`setNodePath`),
  // which conflated "inspect" with "navigate". Drill-down/drill-up move
  // into `MermaidDiagram` itself (double-click, breadcrumbs, "up") — see
  // the `onDrillDown`/`onDrillUp` TODO below, wired up once that task
  // ships them as props.
  const [teamSnapshotId, setTeamSnapshotId] = useState<string | null>(() => get_team_host_session().snapshotId);
  const [teamFollowState, setTeamFollowState] = useState<FollowState>(() => get_team_host_session().followState);
  const [teamHostedViewer, setTeamHostedViewer] = useState<boolean>(() => {
    const session = get_team_host_session();
    return session.hostedViewer ?? session.transport.hostedViewer ?? is_hosted_published_viewer();
  });
  const defaultTeamTransport = useMemo<TeamSocketTransport>(
    () => ({ status: "disconnected", participants: [], hostedViewer: false }),
    [],
  );
  const [teamTransport, setTeamTransport] = useState<TeamSocketTransport>(
    () => get_team_host_session().transport ?? defaultTeamTransport,
  );

  useEffect(() => {
    const sync = () => {
      const next = get_team_host_session();
      setTeamSnapshotId(next.snapshotId);
      setTeamFollowState(next.followState);
      setTeamTransport(next.transport);
      setTeamHostedViewer(
        next.hostedViewer ?? next.transport.hostedViewer ?? is_hosted_published_viewer(),
      );
    };
    const unsub = subscribe_team_host_session(sync);
    sync();
    return () => {
      unsub();
      if (get_team_host_session().shellRendersBar) {
        reset_team_host_session();
      }
    };
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const rawId = (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__;
    const publishedId = typeof rawId === "string" ? rawId.trim() : "";
    if (!publishedId || get_team_host_session().snapshotId) return;
    const key = `se_publish_session_${publishedId}`;
    let sid = "";
    try {
      sid = window.sessionStorage.getItem(key) || "";
    } catch {
      sid = "";
    }
    if (!sid) {
      sid = `v-${Math.random().toString(36).slice(2, 10)}-${Date.now().toString(36)}`;
      try {
        window.sessionStorage.setItem(key, sid);
      } catch {
        /* ignore storage restrictions */
      }
    }
    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const transport = create_team_websocket_transport({
      url: (id) =>
        `${wsProto}//${window.location.host}/ws/rooms/${encodeURIComponent(id)}?session_id=${encodeURIComponent(sid)}`,
      hostedViewer: true,
    });
    configure_team_host_session({
      snapshotId: publishedId,
      transport,
      localSessionId: sid,
      shellRendersBar: true,
      hostedViewer: true,
    });
  }, []);

  const updateTeamFollowState = useCallback((next: FollowState) => {
    setTeamFollowState(next);
    configure_team_host_session({ followState: next });
  }, []);

  const detachTeamFollow = useCallback((reason: string) => {
    setTeamFollowState((prev) => {
      if (!prev.locked) return prev;
      const detached = toggle_follow_participant(prev, null, reason);
      configure_team_host_session({ followState: detached });
      return detached;
    });
  }, []);

  const handleNodeClick = useCallback(
    (nodeId: string) => {
      detachTeamFollow("element_select");
      setSelectedElementId(nodeId);
      setShowDetail(true);
    },
    [detachTeamFollow, setSelectedElementId],
  );

  const handleElementSelect = useCallback(
    (elementId: string) => {
      detachTeamFollow("element_select");
      setSelectedElementId(elementId);
      setShowDetail(true);
      // Also focus diagram on this element's aspect
      fetchElementTree<{ elements: any[] }>(mcp)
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

  // @implements COM-2322 — × on the chip, Esc and a second tree click all clear the selection the same way.
  const clearElementSelection = useCallback(() => setSelectedElementId(null), [setSelectedElementId]);

  // @implements COM-2323 — a second click on the selected tree item clears it.
  const handleTreeSelect = useCallback(
    (elementId: string) => {
      if (elementId === selectedElementId) clearElementSelection();
      else handleElementSelect(elementId);
    },
    [selectedElementId, clearElementSelection, handleElementSelect],
  );

  // @implements COM-2323 — Esc clears the selection (not while typing in a field).
  useEffect(() => {
    if (!selectedElementId) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      const t = event.target as HTMLElement | null;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      clearElementSelection();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedElementId, clearElementSelection]);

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

  // Selecting an aspect (tree header / chip) changes what is shown, not how:
  // it never touches viewMode, so time/media in the address stay as they are.
  // @implements STE-018
  const handleSelectAspect = useCallback(
    (a: string, forceDiagram = false) => {
      // @implements STE-018 — keep the current time x media cell; only the
      // Design x Text (Diagram) cell gets the default-diagram behaviour.
      setDiagramAspect(a);
      // @implements WID-081 — in Design x Graph the aspect overview follows
      // the tree: the aspect name becomes the trace view's selection.
      // @implements COM-1508 — the page reads the view's capability flags, not its name.
      const caps = findView(viewMode)?.view;
      if (caps?.followsTreeAspect && !caps.resetsScopeOnAspect && !forceDiagram) {
        setSelectedElementId(a);
        setNodePath(null);
        return;
      }
      // @implements COM-1301 — the Editor follows the tree aspect: the latest
      // tree selection wins, ?scope= is dropped (the editor re-reads the
      // address and clears its picked profile); ?type= and time/media stay.
      if (caps?.followsTreeAspect && caps.resetsScopeOnAspect && !forceDiagram) {
        setSelectedElementId(a);
        setNodePath(null);
        const url = new URL(window.location.href);
        url.searchParams.delete("scope");
        window.history.replaceState(window.history.state, "", url);
        window.dispatchEvent(new PopStateEvent("popstate"));
        return;
      }
      if (viewMode !== "diagram" && !forceDiagram) return;
      // WID-079: the aspect is now the selection, so design × text shows its
      // diagram rather than the previously selected element's card.
      setSelectedElementId(null);
      setNodePath(null);
      setActiveDiagramType(aspectDefaults[a] || "graph");
      setRefreshKey((k) => k + 1);
    },
    [aspectDefaults, viewMode],
  );

  // ── SCR-008 AC-3: coverage heatmap cell → Spec tree filter ──────────
  // Scoped to one aspect (a heatmap cell) reuses `handleSelectAspect`'s own
  // "put it on the diagram" behavior; unscoped just lands on Diagram. Either
  // way this only ever touches local view state (section/aspect/tree filter)
  // — never `useMetrics`'s shared cache — so it can't trigger a second
  // `run_metrics` call. The metric cards themselves go through
  // `handleOpenReport` instead (WID-032/CON-013).
  const handleNavigateToUncovered = useCallback(
    (aspect?: string) => {
      setViewMode("diagram");
      if (aspect) handleSelectAspect(aspect, true);
      setTreeFilterRequest({ unlinkedOnly: true, onlyThisAspect: !!aspect });
    },
    [handleSelectAspect, setViewMode],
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
  // `registerViewTools` (the plugin's "⟲ Reengineer from code…" on the shell's
  // own Diagram/Trace, in particular). `viewProps` is the generic contract
  // every registered view/tools component receives — see
  // `shell/types.ts`'s `ViewComponentProps`. `useFindView` (unlike a plain
  // `findView` call) subscribes to the registry, so the moment a plugin
  // bundle registers a matching view id, `activeView` picks it up and this
  // component re-renders with it — no reload needed. ─────────────────────
  const activeView = useFindView(viewMode)?.view;
  const [viewToolbarHost, setViewToolbarHost] = useState<HTMLDivElement | null>(null);
  const headerActions = useHeaderActions();
  const { activeCount: inboxActiveCount } = useOwnerInboxItems(inboxRequested);
  const crossViewTools = useViewTools(viewMode);
  const viewProps: ViewComponentProps = useMemo(
    () => ({
      viewMode,
      selectedId: selectedElementId,
      // @implements WID-110 — a ticker click opens the element in the right panel.
      onSelect: (id: string | null) => { setSelectedElementId(id); if (id) setShowDetail(true); },
      setViewMode,
      window: observationWindow,
      setWindow: setObservationWindow,
      toolbarHost: viewToolbarHost,
    }),
    [viewMode, selectedElementId, setSelectedElementId, setViewMode, observationWindow, viewToolbarHost],
  );
  const ActiveViewComponent = viewMode !== "diagram" ? activeView?.component : undefined;
  const ActiveViewTools = activeView?.tools;

  // ── Fix (view-registration race, 2026-09-20 acceptance): a requested
  // view not registered YET (persisted `specEditor.viewMode` from a
  // session with a plugin bundle, a `?view=` deep link, or the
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
  // @implements COM-880 — after the last retry a failed plugin load stays visible in the view
  // instead of silently falling back to the default one.
  const pluginLoadError = pluginsReady ? pluginsState.results.find((r) => r.error)?.error : undefined;
  useEffect(() => {
    if (!viewMissing || !pluginsReady || pluginLoadError) return;
    // @implements COM-669 — loading is done and the view id is still not
    // registered (e.g. a removed `?view=agents`): open the default view with
    // no toast and no console error, and drop the dead id from the address.
    const params = new URLSearchParams(window.location.search);
    if (params.has("view")) {
      params.delete("view");
      const search = params.toString();
      window.history.replaceState(window.history.state, "", `${window.location.pathname}${search ? `?${search}` : ""}${window.location.hash}`);
    }
    setViewMode(defaultViewForSection("spec"));
  }, [viewMissing, pluginsReady, pluginLoadError, viewMode]);

  // ── Render ─────────────────────────────────────────────────────

  if ((!connected && !error) || linkPending) {
    return (
      <>
        <Head>
          <title>Spec Editor</title>
          <style>{`@keyframes spin{to{transform:rotate(360deg)}}*,:before,:after{box-sizing:border-box;margin:0;padding:0}body{background:var(--bg);color:var(--text);font-family:var(--font)}`}</style>
        </Head>
        <main className="app">
          <LoadingState
            message={uiText("appConnecting")}
            source={uiText("appSourceMcpServer")}
            onRetry={retryConnect}
          />
        </main>
      </>
    );
  }

  const drawerOpen = drawerMode && sidebarVisible;
  const inboxModelElementSelected =
    inboxRequested &&
    Boolean(
      selectedElementId &&
      !selectedElementId.startsWith("Q-") &&
      /^[A-Z]{2,5}(?:-[A-Z0-9]+)*-\d+$/.test(selectedElementId),
    );
  const showRightDetail = Boolean(
    showDetail &&
    selectedElementId &&
    (!viewHasOwnInspector(viewMode) || inboxModelElementSelected) &&
    !(
      viewMode !== "workspace" &&
      viewMode !== "report" &&
      viewMode !== "catalog" &&
      viewMode !== "methodology-wizard" &&
      !inboxRequested &&
      axisOfView(allAxisViews(), viewMode).timeAxis === "design" &&
      axisOfView(allAxisViews(), viewMode).mediaAxis === "text"
    ),
  );
  const sidebarToggle = (
    <SidebarDrawerToggle
      ref={sidebarToggleRef}
      open={sidebarVisible}
      onToggle={() => {
        setSidebarVisible(v => !v);
        requestAnimationFrame(() => sidebarToggleRef.current?.focus());
      }}
    />
  );

  return (
    <>
      <Head>
        <title>Spec Editor</title>
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <style>{`@keyframes spin{to{transform:rotate(360deg)}}*,:before,:after{box-sizing:border-box;margin:0;padding:0}body{background:var(--bg);color:var(--text);font-family:var(--font)}`}</style>
      </Head>

      <main
        className="app app-layout"
        data-spec-id="SCR-006"
        data-unauthorized-view={unauthorizedView ? "true" : undefined}
      >
        {!unauthorizedView && <StandBanner />}
        {!unauthorizedView && <ArchiveSourcesNotice />}
        {/* CON-020: the failed connection is a finite state with a reason
            and a retry that re-runs initialization, not a page reload. */}
        {error && <ErrorBanner message={error} onRetry={retryConnect} />}

        {/* ── Row 1: app bar (WID-056) — the sidebar toggle + primary
            section navigation sit on the left, the centre is deliberately
            empty. `appbar-actions` on the right holds exactly the App
            bar's GLOBAL actions, always in this fixed order, at fixed
            pixel positions, across every section — never hidden, never
            reordered: the Owner Inbox counter badge, then any plugin header
            action (`registerHeaderAction` — the "Breakpoint" capture
            button among them today) in registration order. Spec's own
            authoring actions (create, `EditToolbar`) are NOT global —
            WID-056 requires them to render only while the Spec section is
            active, and to be hidden (not disabled) everywhere else, so
            they never duplicate a section's own panel.
            `EditToolbar` no longer carries an export control — WID-057
            requires a control to be absent, not disabled, once its action
            isn't backed by real data; see `EditToolbar.tsx`'s doc comment.
            ─────────────────────────────────────────────────────────────── */}
        {/* CON-075: the AxisMatrix sits in the top-left corner OUTSIDE the
            app bar (own slot, own stacking context); header buttons live to its right. */}
        {/* Two-column shell: the left column starts at y=0 (ticker, matrix,
            tree); the main column holds the slim toolbar above the views. */}
        <div className="main-content">
            {drawerOpen && <button className="sidebar-drawer-backdrop" aria-label={uiText("navClose")} onClick={closeSidebar} />}
            <div id="element-navigation" className={`panel-left${sidebarVisible ? " sidebar-visible" : " sidebar-hidden"}`} style={{ width: panelLeft.width }}>
              {drawerOpen && <div className="sidebar-drawer-header">{sidebarToggle}</div>}
              {ticker?.name && <ProjectTicker name={ticker.name} logo={ticker.logo} />}
              {!unauthorizedView && (
                <div className="axis-matrix-corner">
                  <AxisMatrix
                    value={viewMode}
                    onChange={(mode) => {
                      // CON-114: choosing a time/media view leaves the Inbox.
                      detachTeamFollow("tab_switch");
                      hideTooltip(); // REQ-183: the clicked tile's tooltip closes
                      setViewMode(mode);
                    }}
                    onOpenInbox={() => {
                      // CON-114: the Inbox replaces the selection; nothing is remembered.
                      inboxExplicitRef.current = false;
                      setViewMode(defaultViewForSection("inbox"));
                    }}
                  />
                </div>
              )}
              <Sidebar
                selectedElementId={selectedElementId}
                onSelectReqsElement={handleTreeSelect}
                focusAspect={diagramAspect}
                aspectOrder={aspects}
                onSelectAspect={handleSelectAspect}
                filterRequest={treeFilterRequest}
                onOpenLineage={handleOpenLineage}
              />
              {/* @implements WID-109 @implements CON-106 — drag to resize, double-click to reset. */}
              <div
                className={`panel-resizer${panelLeft.isDragging ? " panel-resizer--active" : ""}`}
                {...panelLeft.handleProps}
                data-testid="panel-left-resizer"
                data-tip="Drag to resize · double-click to reset"
              />
            </div>

          <div className="main-column">
          {/* WID-056: the slim toolbar — top-right of the main column; every former
              header control plus the current view's own tools, each rendered once. */}
          <div className="slim-toolbar" data-spec-id="WID-056">
            {!drawerOpen && sidebarToggle}
            {/* @implements SRC-1256 — the screen title lives in this header row, so no screen spends a row of its own on it.
                @implements REQ-101 — CON-149's one marker is ViewQuestionLine's root, not this host too. */}
            {activeView?.label && (
              <div ref={setReportHeaderHost} className="slim-toolbar-title" data-testid="screen-title">
                {(viewMode === "diagram" && !selectedElementId && activeReport) || activeView.hostsToolbar ? null : (
                  <ViewQuestionLine
                    viewId={viewMode}
                    mainNumber={sectionOfView(viewMode) === "inbox" ? { label: uiText("viewQuestionInboxNumber"), value: inboxActiveCount ?? 0 } : undefined}
                  />
                )}
              </div>
            )}
            {selectedElementId && !selectedElementId.startsWith("Q-") && (
              <span className="toolbar-chip" data-testid="selected-element-chip" data-spec-id="CON-189">
                <span className="toolbar-chip-label">{selectedElementId}</span>
                <button
                  type="button"
                  className="toolbar-chip-clear"
                  data-testid="selected-element-chip-clear"
                  aria-label={`Clear selection ${selectedElementId}`}
                  onClick={clearElementSelection}
                >
                  ×
                </button>
              </span>
            )}
            {activeView?.hostsToolbar && (
              <div ref={setViewToolbarHost} className="slim-toolbar-view-tools" id="atlas-toolbar-host" />
            )}
            {/* REQ-176: a view hosting its controls in this row gets the rest behind one menu. */}
            <ShellToolsMenu collapsed={!!activeView?.hostsToolbar || (tabletUiEnabled && compactLayout)}>
            {(ActiveViewTools || crossViewTools.length > 0 || (viewMode === "diagram" && dirty)) && (
              <div className="slim-toolbar-view-tools">
                {ActiveViewTools && <ActiveViewTools {...viewProps} />}
                {crossViewTools.map((Tool, i) => (
                  <Tool key={i} {...viewProps} />
                ))}
                {/* @implements REQ-193 — the unprompted Update button says on hover what it will do. */}
                {viewMode === "diagram" && dirty && (
                  <>
                  <span id="model-update-reason" className="toolbar-update-reason">
                    Model changed since this view loaded.
                  </span>
                  <button
                    className="toolbar-btn toolbar-btn-action"
                    aria-describedby="model-update-reason"
                    onClick={() => {
                      setRefreshKey((k) => k + 1);
                      setDirty(false);
                    }}
                    data-tip="Diagram is outdated — click to refresh it with the latest elements."
                  >
                    🔄 Update
                  </button>
                  </>
                )}
              </div>
            )}
            {!unauthorizedView && <PipelineIndicator />}
            {!unauthorizedView && sectionOfView(viewMode) === "spec" && (
              <div className="edit-toolbar-wrap" data-spec-id="WID-023">
                <EditToolbar
                  defaultAspect={diagramAspect ?? undefined}
                  onCreated={handleElementCreated}
                />
              </div>
            )}
            {!unauthorizedView && <HeaderActions actions={headerActions} />}
            <ThemeSwitch />
            </ShellToolsMenu>
            {/* @implements COM-3243 — scope static read-only fallback badge exclusively to hosted published-link viewers. */}
            {teamSnapshotId && (
              <TeamPresenceBar
                snapshotId={teamSnapshotId}
                transport={teamTransport}
                hostedViewer={teamHostedViewer}
                followState={teamFollowState}
                onFollowChange={updateTeamFollowState}
                onPresenceChange={(nextPresence) => {
                  configure_team_host_session({ presence: nextPresence });
                }}
                onApplyFollowViewport={(target: FollowTargetSnapshot) => {
                  if (target.camera) {
                    configure_team_host_session({ camera: { ...target.camera } });
                  }
                  if (target.activeTab && findView(target.activeTab)) {
                    setViewMode(target.activeTab as ViewMode);
                  }
                  if (target.selectedElementId !== undefined) {
                    setSelectedElementId(target.selectedElementId ?? null);
                    if (viewMode !== "atlas" && target.selectedElementId) {
                      setShowDetail(true);
                    }
                  }
                  if (typeof target.inspectorOpen === "boolean") {
                    configure_team_host_session({ inspectorOpen: target.inspectorOpen });
                  }
                }}
              />
            )}
            {!unauthorizedView && (
              <PublishAction
                onPublished={(snapshotId) => {
                  const hosted = is_hosted_published_viewer();
                  const localTransport =
                    typeof teamTransport.hostedViewer === "boolean"
                      ? teamTransport
                      : { ...teamTransport, hostedViewer: hosted };
                  setTeamSnapshotId(snapshotId);
                  setTeamHostedViewer(hosted);
                  configure_team_host_session({
                    snapshotId,
                    transport: localTransport,
                    followState: create_initial_follow_state(),
                    shellRendersBar: true,
                    hostedViewer: hosted,
                  });
                }}
                onUnpublished={() => {
                  setTeamSnapshotId(null);
                  configure_team_host_session({ snapshotId: null, presence: null });
                }}
              />
            )}
          </div>
          <div className="main-body">
          <RightDetailPanelProvider>
          {/* Center: Diagram (Mermaid, special-cased — see
              `shell/specSection.ts`'s doc comment for why) or the active
              view's registered `component` (Trace map and every plugin
              view alike).
              @implements WID-079 — with an element selected, design × text
              is the element card (`ElementDetail` below), never Mermaid. */}
          <div className="panel-center" data-spec-id="WID-103" data-view-id={viewMode}>
            <PageContent>
            {viewMode === "diagram" && !selectedElementId ? (
              <div className="diagram-area" data-testid="view-diagram" data-spec-id="SCR-009">
                {/* WID-057: there used to be a "Kanban Board" diagram type
                    here that always pointed an <iframe> at a board URL
                    baked into this component. It's gone rather than hidden
                    — there's no project/element config yet that supplies a
                    real board URL, and a control whose external link isn't
                    sourced from data doesn't render at all. Re-add it (as
                    its own aspect-scoped diagram-type entry above) once
                    such a config value exists, gated on that value being
                    present. */}
                {/* STE-018: no Mermaid diagram in Design × Text. */}
                {/* COM-007/SCR-008: validation and metrics are rendered by the
                    design × text dashboard itself, never by the page.
                    CON-013: a card's report replaces the dashboard while
                    `activeReport` is set; CON-014's Back restores it.
                    WID-059: a resolvable issue id opens that element via
                    `handleElementSelect`, which never touches `viewMode`. */}
                {activeReport ? (
                  <DetailReportHeaderHost.Provider value={reportHeaderHost}>
                  <DetailReportRouter
                    reportId={activeReport}
                    aspectFilter={reportAspectFilter}
                    onBack={handleCloseReport}
                    onNavigate={handleElementSelect}
                  />
                  </DetailReportHeaderHost.Provider>
                ) : (
                  <AspectDashboard
                    aspect={diagramAspect}
                    onSelectElement={handleElementSelect}
                    onNavigateToUncovered={handleNavigateToUncovered}
                    onOpenReport={handleOpenReport}
                    initialTab="metrics"
                    focusCardId={focusCardOnReturn}
                    onCardFocusRestored={handleCardFocusRestored}
                  />
                )}
              </div>
            ) : /* @implements COM-356 — the run × text column (the log or the
                   element's own run-time text) never carries the duty
                   summary; it lives only in the Inbox header, which an
                   explicit Inbox request still reaches with nothing selected.
                   @implements WID-084 — run × text shows no delivery board; the
                   board is the design × dynamic tab «Delivery».
                   @implements WID-034 — the Workspace view (SCR-020) sits in the
                   run × text cell too but renders its own panels (the agents
                   tab's Log), so it is never swapped for the log/text. */
              viewMode !== "workspace" &&
              !selectedElementId &&
              !inboxRequested &&
              axisOfView(allAxisViews(), viewMode).timeAxis === "run" &&
              axisOfView(allAxisViews(), viewMode).mediaAxis === "text" ? (
              <RunTextLog />
            ) : viewMode !== "workspace" &&
              selectedElementId &&
              !inboxRequested &&
              axisOfView(allAxisViews(), viewMode).timeAxis === "run" &&
              axisOfView(allAxisViews(), viewMode).mediaAxis === "text" ? (
              <ElementRuntimeText
                key={selectedElementId}
                elementId={selectedElementId}
                window={observationWindow}
                onSelectView={openAxisCombination}
              />
            ) : /* @implements WID-116 — selecting a report row keeps the table in the main column. */
              /* @implements WID-168 — the module library catalog stays in the main column when an element is selected. */
              /* @implements WID-169 — the methodology selection wizard stays in the main column when an element is selected. */
              viewMode !== "workspace" &&
              viewMode !== "report" &&
              viewMode !== "catalog" &&
              viewMode !== "methodology-wizard" &&
              selectedElementId &&
              !inboxRequested &&
              axisOfView(allAxisViews(), viewMode).timeAxis === "design" &&
              axisOfView(allAxisViews(), viewMode).mediaAxis === "text" ? (
              <ElementDetail
                key={selectedElementId}
                elementId={selectedElementId}
                window={observationWindow}
                placement="main"
                onChanged={handleElementChanged}
                onOpenLineage={handleOpenLineage}
              />
            ) : ActiveViewComponent ? (
              <PluginViewBoundary viewId={String(activeView?.id ?? "")}>
                <ActiveViewComponent {...viewProps} />
              </PluginViewBoundary>
            ) : (
              // Fix (view-registration race, 2026-09-20 acceptance): never
              // silently substitute Diagram here — this neutral, always-
              // present placeholder renders for as long as `viewMode`
              // isn't registered yet, and disappears the instant it is
              // (`activeView` above is reactive) or once the "not
              // available, falling back" effect above redirects away.
              // CON-020: bounded like every other wait — if the view never
              // registers and the fallback effect above never redirects,
              // this turns into a timeout error naming the registry rather
              // than spinning forever.
              // COM-224: once plugins settled and the view is still missing,
              // say so explicitly and offer the default section.
              (pluginLoadError ? (
                <div className="empty-state" data-testid="plugin-load-error" role="alert">
                  {`Plugin UI failed to load: ${pluginLoadError}`}
                </div>
              ) : (
                <div className="empty-state" data-testid="view-pending">
                  <LoadingState
                    message={uiText("appViewPending")}
                    source={uiText("appSourceViewRegistry")}
                  />
                </div>
              ))
            )}
            </PageContent>
          </div>

          {/* COM-515: the selected element's view card — shown for every
              view, since it carries the element's own aggregate; skipped
              (WID-079) when the centre already is that element's text card.
              A fixed width, not sized by the loading card, so the centre panel
              (and the Interaction viewport fitted to it, CON-062) does not
              resize while the card fills in. */}
          {/* @implements REQ-181 — the Atlas docks its own inspector in its root, so the
              host reserves no card column and the root reaches the viewport right edge. */}
          {/* @implements SRC-BUG-1002 — Traces docks its own inspector too: no extra shell column, no "No image view" line. */}
          {/* @implements REQ-214 — Agents owns its run inspector; selection does not reserve a card column. */}
          {/* @implements CON-054 — under media=dynamic (design and run) the right column is the lineage panel or a scenario's steps. */}
          {/* @implements WID-084 — the Delivery board keeps its full width; its element opens in the
              Delivery inspector (the right panel, WID-115), so selection reserves no card column. */}
          {/* @implements REQ-517 — at tablet width (<= 1199px), never stack both view-card-slot
              and RightDetailPanel side by side; RightDetailPanel takes precedence while open. */}
          {selectedElementId && !(compactLayout && showRightDetail) && viewMode !== "report" && viewMode !== "atlas" && !viewHasOwnInspector(viewMode) && viewMode !== "overview" && viewMode !== "timeline" && viewMode !== "delivery" && !inboxRequested && (
            <div data-spec-id="WID-156" className="view-card-slot">
              {viewMode !== "workspace" &&
                !inboxRequested &&
                axisOfView(allAxisViews(), viewMode).mediaAxis === "dynamic" && (
                  <DynamicSidePanel elementId={selectedElementId} onSelect={handleDetailNavigate} />
                )}
              {/* @implements CON-126 — Design × Graph shows its own inspector
                  (GraphInspector) for the selected element; the unavailable-view
                  placeholder is never its main content. */}
              {(viewMode === "workspace" ||
                (axisOfView(allAxisViews(), viewMode).mediaAxis !== "text" &&
                  axisOfView(allAxisViews(), viewMode).mediaAxis !== "dynamic" &&
                  !(
                    axisOfView(allAxisViews(), viewMode).timeAxis === "design" &&
                    axisOfView(allAxisViews(), viewMode).mediaAxis === "image"
                  ))) && (
                <ViewCard
                  key={`card-${selectedElementId}`}
                  elementId={selectedElementId}
                  time={axisOfView(allAxisViews(), viewMode).timeAxis === "run" ? "run-time" : "design-time"}
                  media={axisOfView(allAxisViews(), viewMode).mediaAxis}
                  window={observationWindow}
                  onSelectView={openAxisCombination}
                />
              )}
              {viewMode !== "workspace" &&
                !inboxRequested &&
                axisOfView(allAxisViews(), viewMode).timeAxis === "design" &&
                (axisOfView(allAxisViews(), viewMode).mediaAxis === "image" ||
                  axisOfView(allAxisViews(), viewMode).mediaAxis === "dynamic") && (
                  <ElementViewQuietLine
                    key={`quiet-${selectedElementId}`}
                    elementId={selectedElementId}
                    media={axisOfView(allAxisViews(), viewMode).mediaAxis as "image" | "dynamic"}
                  />
                )}
              {viewMode !== "workspace" &&
                !inboxRequested &&
                axisOfView(allAxisViews(), viewMode).timeAxis === "design" &&
                axisOfView(allAxisViews(), viewMode).mediaAxis === "text" && (
                  <>
                    <CriterionPanel elementId={selectedElementId} />
                    <LineagePanel elementId={selectedElementId} onSelect={handleDetailNavigate} />
                  </>
                )}
            </div>
          )}

          {/* Right panel: Element Detail — only for views with no inspector
              of their own (see `viewHasOwnInspector`); `showDetail` itself
              stays untouched so this panel comes right back when the user
              returns to Diagram or another core/plugin view that relies on it. */}
          {/* @implements CON-131 — one card per address: the right panel is not mounted
              while the centre already is that element's design × text card. */}
          {/* @implements WID-116, CON-157 — Report opens the selected element's card and source checklist on the right. */}
          {showRightDetail && selectedElementId && (
            <RightDetailPanel minMainWidth={compactLayout ? 340 : 0}>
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
              {/* @implements WID-115 — the same card as the main column; the
                  Delivery tab's inspector opens it with Delivery expanded. */}
              <ElementDetail
                key={selectedElementId}
                elementId={selectedElementId}
                window={observationWindow}
                placement={viewMode === "delivery" ? "inspector" : "panel"}
                onNavigate={handleDetailNavigate}
                onChanged={handleElementChanged}
                onOpenLineage={handleOpenLineage}
                onClose={closeDetail}
              />
            </RightDetailPanel>
          )}
          </RightDetailPanelProvider>
          </div>
          {/* @implements REQ-403 — the floating widgets (the breakpoint widget, WID-022)
              dock in this bottom-right row, so they never cover a panel, label or control. */}
          <div className="shell-widget-dock" id="shell-widget-dock" />
          {!unauthorizedView && <OssFeedbackWidget />}
          </div>
        </div>

        {lineageRootId && (
          <LineageDialog
            key={lineageRootId}
            rootId={lineageRootId}
            onNavigate={handleElementSelect}
            onClose={() => setLineageRootId(null)}
          />
        )}
      </main>
    </>
  );
}
