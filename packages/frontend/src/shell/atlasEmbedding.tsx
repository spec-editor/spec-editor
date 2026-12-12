/**
 * Atlas embedding — wraps the plugin's Atlas view so it runs in host-chrome mode and is styled by host theme tokens only.
 *
 * @implements REQ-176 — header controls render into the shell toolbar container (`toolbarHost`).
 * @implements REQ-180 — mounts the plugin with `initialView` {representation}, controls `representation` and follows `onViewChange`; an older bundle only gets a visible notice (REQ-010: no fallback that drives its own switcher).
 * @implements REQ-183 — the old-bundle traces notice is one dismissible host-style banner portalled into the view header row (`toolbarHost`).
 * @implements REQ-175 — `features.chrome = "host"`: no plugin sidebar, footer or branding; selection goes through selectedId/onSelect.
 * @implements REQ-211 — the right column is resized by the shared side-panel resizer (WID-109) and keeps its stored width.
 * @implements COM-1532 — visible Edit toggle, off by default, kept for the session without remounting the workspace.
 * @implements COM-1918 — the Edit toggle is drawn as a switch with a track and a knob in host theme colours (role=switch, keyboard toggle and label unchanged).
 * @implements WID-126 — Traces follows the tree: a tree click rescopes it (the plugin is not handed the selection, so it never switches to the model view), the tree filter narrows the paths and a fresh catalogue makes the first remaining path the selected one; with no selection and no filter the aspect connectivity diagram (WID-077) replaces the graph.
 * @implements WID-088 — with nothing selected Traces also shows the coverage matrix of the whole model under that diagram; it is the matrix's only home.
 * @implements CON-143 — a click on a Code location button opens a read-only view of the file at the line, the line highlighted.
 * @implements CON-209 — atlas status variables include --se-atlas-status-tested.
 * @implements REQ-178 — both tiles share this component and expose their active host view without changing the plugin's identity.
 */
import { createElement, useCallback, useEffect, useRef, useState, type ComponentType, type CSSProperties, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import type { ViewComponentProps } from "./types";
import { useResizable } from "@/layout/useResizable";
import { pluginsState, usePluginsReady } from "./pluginLoader";
import { AtlasEditSwitch } from "./AtlasEditSwitch";
import { LoadingState } from "@/components/ui";
import { viewQuestionText } from "@/components/ViewQuestionLine";
import { TraceAspectDiagram } from "./TraceAspectDiagram";
import { ModelCoverageMatrix } from "@/views/CoverageMatrix";

import { loadTreeFilter, subscribeTreeFilter } from "@/components/sidebar/model";
import { McpClient, getMcpUrl, getProjectPath } from "@/mcp/McpClient";
import { getAtlasEditMode, setAtlasEditMode, type AtlasPreparedCatalog } from "./atlasHost";

type Representation = "map" | "traces" | "coverage" | "work" | "priority" | "gaps";
type InitialView = { viewId?: string; representation?: Representation };

/** Minimum Atlas plugin version that supports `AtlasChromeOptions.initialView` / `representation` / `onViewChange` (Codex plugin task 23). */
export const ATLAS_VIEW_OPTION_MIN_VERSION = "0.2.0";

function versionAtLeast(have: string, min: string): boolean {
  const a = have.split(".").map(Number);
  const b = min.split(".").map(Number);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const d = (a[i] || 0) - (b[i] || 0);
    if (d !== 0) return d > 0;
  }
  return true;
}

function atlasPluginSupportsViewOption(): boolean {
  const m = pluginsState.results.find((r) => r.manifest?.name === "atlas")?.manifest;
  return !!m && versionAtLeast(m.version, ATLAS_VIEW_OPTION_MIN_VERSION);
}

/** Atlas theme variable -> host token (light and dark come from the host's own theme blocks). */
export const ATLAS_HOST_THEME_TOKENS: Record<string, string> = {
  "--se-atlas-text": "var(--text)",
  "--se-atlas-background": "var(--bg)",
  "--se-atlas-surface": "var(--bg-panel)",
  "--se-atlas-border": "var(--border)",
  "--se-atlas-accent": "var(--accent)",
  "--se-atlas-button-background": "var(--bg-panel)",
  "--se-atlas-button-text": "var(--text)",
  "--se-atlas-button-border": "var(--border)",
  "--se-atlas-status-confirmed": "var(--status-ok)",
  "--se-atlas-status-reviewed": "var(--status-info)",
  // @implements CON-209
  "--se-atlas-status-tested": "var(--accent)",
  "--se-atlas-status-draft": "var(--status-warn)",
  "--se-atlas-status-blocked": "var(--status-fail)",
  "--se-atlas-status-deprecated": "var(--text-muted)",
};

function currentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "light";
  const set = document.documentElement.getAttribute("data-theme");
  if (set === "light" || set === "dark") return set;
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

type CodeViewerState = { path: string; line: number; start: number; content: string; error?: string };

/** @implements CON-143 — read-only file view at the line; the plugin has no host hook for its Code location buttons. */
function CodeViewer({ viewer, onClose }: { viewer: CodeViewerState; onClose: () => void }) {
  return (
    <div data-testid="code-viewer" data-spec-id="WID-154" role="dialog" aria-label={`${viewer.path}:${viewer.line}`}
      style={{ position: "absolute", inset: "10% 5%", zIndex: 50, display: "flex", flexDirection: "column", background: "var(--bg-panel)", color: "var(--text)", border: "1px solid var(--border)" }}>
      <div style={{ padding: 8 }}>
        <strong>{viewer.path}:{viewer.line}</strong>{" "}
        <button type="button" className="toolbar-btn" data-testid="code-viewer-close" aria-label="Close" onClick={onClose}>×</button>
      </div>
      {viewer.error && <p role="alert">{viewer.error}</p>}
      <pre data-spec-id="CON-143" style={{ margin: 0, overflow: "auto", flex: 1 }}>
        {viewer.content.split("\n").map((text, i) => {
          const n = viewer.start + i;
          return (
            <div key={n} data-testid={n === viewer.line ? "code-viewer-line-active" : "code-viewer-line"} data-line={n}
              style={n === viewer.line ? { background: "rgba(255, 213, 0, 0.35)" } : undefined}>
              {String(n).padStart(5)}  {text}
            </div>
          );
        })}
      </pre>
    </div>
  );
}

/** Share this component between both tiles. Only a different prepared view/project
 * changes the embedded component's key; representation changes stay controlled. */
export function withHostChrome(Inner: ComponentType<ViewComponentProps>): ComponentType<ViewComponentProps> {
  function AtlasSession(props: ViewComponentProps & { launch: InitialView; supported: boolean; onResolved: (viewId: string | null) => void; bannerDismissed: boolean; dismissBanner: () => void }) {
    const { launch, supported, onResolved, bannerDismissed, dismissBanner, ...viewProps } = props;
    const tileId = props.viewMode === "trace" ? "trace" : "atlas";
    const [initialView] = useState(() => launch);
    const [accepted, setAccepted] = useState<{ tile: string; representation: Representation } | null>(null);
    const representation = accepted?.tile === tileId ? accepted.representation : tileId === "trace" ? "traces" : "map";
    const latest = useRef(props);
    latest.current = props;
    // The tree owns the Traces scope. Picking a card only changes the plugin's
    // inspector; reporting it as a tree selection would remount and narrow the scope.
    const onSelect = useCallback((id: string | null) => {
      if (latest.current.viewMode !== "trace") latest.current.onSelect(id);
    }, []);
    const onViewChange = useCallback((state: { viewId: string | null; representation: Representation }) => {
      latest.current.onResolved(state.viewId);
      const tile = state.representation === "traces" ? "trace" : "atlas";
      setAccepted({ tile, representation: state.representation });
      if (tile !== (latest.current.viewMode === "trace" ? "trace" : "atlas")) latest.current.setViewMode(tile);
    }, []);
    const viewOptions = supported ? { initialView, representation, onViewChange } : {};
    const [editOn, setEditOn] = useState(getAtlasEditMode);
    const [theme, setTheme] = useState(currentTheme);
    useEffect(() => {
      const obs = new MutationObserver(() => setTheme(currentTheme()));
      obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
      return () => obs.disconnect();
    }, []);
    // @implements CON-107 — REQ-211: share the detail panels' limits and stored width.
    const inspector = useResizable({
      storageKey: "specEditor.panelRightWidth",
      defaultWidth: 320,
      min: 280,
      max: () => (typeof window === "undefined" ? 720 : Math.max(280, Math.floor(window.innerWidth * 0.6))),
      grow: "left",
    });
    const root = useRef<HTMLDivElement>(null);
    const [viewer, setViewer] = useState<CodeViewerState | null>(null);
    const openCodeLocation = (e: MouseEvent<HTMLDivElement>) => {
      const button = (e.target as HTMLElement).closest?.("button.code-location");
      const label = button?.getAttribute("aria-label") ?? "";
      if (!button || !label.startsWith("Show file ")) return;
      e.stopPropagation();
      e.preventDefault();
      const path = label.slice("Show file ".length);
      const shown = button.querySelector("code")?.textContent ?? "";
      const line = Number(shown.slice(path.length).match(/^:(\d+)/)?.[1] ?? 1);
      const start = Math.max(1, line - 20);
      setViewer({ path, line, start, content: "" });
      new McpClient(getMcpUrl())
        .callToolJson<{ content?: string; start_line?: number; error?: string }>("read_file", { code_dir: getProjectPath().replace(/\/$/, ""), file_path: path, start_line: start, end_line: line + 40 })
        .then((r) => setViewer({ path, line, start: r.start_line ?? start, content: r.content ?? "", error: r.error }))
        .catch((err: unknown) => setViewer({ path, line, start, content: "", error: err instanceof Error ? err.message : String(err) }));
    };
    // @implements REQ-403 — the handle fills the column gap beside the open inspector
    // (globals.css) from the inspector's top down, so it covers neither the canvas,
    // the inspector nor the host row above them.
    const [inspectorTop, setInspectorTop] = useState<number | null>(null);
    useEffect(() => {
      const el = root.current;
      if (!el) return;
      const sync = () => {
        const panel = el.querySelector(".host-chrome:not(.inspector-hidden) > .inspector");
        setInspectorTop(panel ? Math.round(panel.getBoundingClientRect().top - el.getBoundingClientRect().top) : null);
      };
      sync();
      const obs = new MutationObserver(sync);
      obs.observe(el, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
      const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(sync);
      resize?.observe(el);
      return () => {
        obs.disconnect();
        resize?.disconnect();
      };
    }, []);
    // The shell's callback ref updates this when its toolbar mounts or changes.
    const toolbarHost = props.toolbarHost ?? null;
    // Atlas consumes top-level chrome and toolbarContainer options.
    // @implements CON-207 — the question moves from the shell toolbar row to the Atlas breadcrumb row.
    const extra = { theme, toolbarHost, editingEnabled: editOn, chrome: "host" as const, viewQuestion: viewQuestionText(tileId === "trace" ? "trace" : "overview"), toolbarContainer: toolbarHost, features: { chrome: "host", inspectorStats: true }, onSelect, ...viewOptions };
    return (
      <div
        ref={root}
        onClickCapture={openCodeLocation}
        data-testid={`view-${tileId}`}
        style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0, position: "relative", "--atlas-inspector-width": `${inspector.width}px` } as CSSProperties}
      >
        {inspectorTop !== null && (
          <div
            data-spec-id="WID-109"
            className={`panel-resizer${inspector.isDragging ? " panel-resizer--active" : ""}`}
            {...inspector.handleProps}
            data-testid="atlas-inspector-resizer"
            style={{ right: inspector.width, top: inspectorTop }}
          />
        )}
        {viewer && <CodeViewer viewer={viewer} onClose={() => setViewer(null)} />}
        <div style={{ display: "contents", ...(ATLAS_HOST_THEME_TOKENS as CSSProperties) }}>
          {!supported && tileId === "trace" && !bannerDismissed && toolbarHost &&
            createPortal(
              <div className="plugin-load-notice atlas-traces-banner" role="status" data-testid="atlas-traces-notice" data-spec-id="CON-191">
                <span>Traces view needs plugin ≥ {ATLAS_VIEW_OPTION_MIN_VERSION}</span>
                <button type="button" className="plugin-load-notice-dismiss" aria-label="Dismiss" data-testid="atlas-traces-notice-dismiss" onClick={dismissBanner}>
                  ✕
                </button>
              </div>,
              toolbarHost,
            )}
          {toolbarHost &&
            createPortal(
              <AtlasEditSwitch
                checked={editOn}
                onChange={(checked) => {
                  setAtlasEditMode(checked);
                  setEditOn(checked);
                }}
              />,
              toolbarHost,
            )}
          {createElement(Inner as ComponentType<ViewComponentProps & typeof extra>, { ...viewProps, ...extra, selectedId: tileId === "trace" ? (undefined as unknown as null) : viewProps.selectedId })}
        </div>
      </div>
    );
  }

  return function AtlasHostChrome(props: ViewComponentProps) {
    const ready = usePluginsReady();
    const supported = atlasPluginSupportsViewOption();
    const host = typeof window === "undefined" ? undefined : window.__specEditor?.atlas;
    const needsCatalog = props.viewMode === "trace";
    // REQ-183: the notice is dismissed once per page, not per session remount.
    const [bannerDismissed, setBannerDismissed] = useState(false);
    const dismissBanner = useCallback(() => setBannerDismissed(true), []);
    const [treeFilter, setTreeFilter] = useState(loadTreeFilter);
    useEffect(() => subscribeTreeFilter(() => setTreeFilter(loadTreeFilter())), []);
    const filter = treeFilter.trim();
    const element = props.selectedId;
    const scopeKey = JSON.stringify([element, filter]);
    // REQ-178: the session keeps its identity across the tile switch; only a different Traces scope remounts it.
    const traceScope = useRef(scopeKey);
    if (props.viewMode === "trace") traceScope.current = scopeKey;
    const noScope = supported && props.viewMode === "trace" && !element && !filter;
    const [loaded, setLoaded] = useState<{ host: typeof host; key: string; catalog: AtlasPreparedCatalog | null } | null>(null);
    // Keep the selected prepared view while switching its representation. Opening
    // Atlas initially has no viewId and therefore opens the plugin's default view.
    const [chosen, setChosen] = useState<{ projectId: string; viewId?: string; mount: number } | null>(null);
    const resolved = useRef<string | null>(null);
    const onResolved = useCallback((viewId: string | null) => { resolved.current = viewId; }, []);
    useEffect(() => {
      const controller = new AbortController();
      // @implements REQ-200 — Model opens directly from the snapshot. Only
      // Traces needs a prepared catalogue; a stalled catalogue must not keep
      // the release demo's canvas from mounting.
      if (!ready || !needsCatalog || noScope || (loaded?.host === host && loaded?.key === scopeKey)) return () => controller.abort();
      if (!supported || !host?.loadPrepared) {
        setLoaded({ host, key: scopeKey, catalog: null });
        return () => controller.abort();
      }
      host.loadPrepared(controller.signal, { element: element ?? null, aspect: null, filter }).then(
        catalog => { if (!controller.signal.aborted) setLoaded({ host, key: scopeKey, catalog }); },
        () => { if (!controller.signal.aborted) setLoaded({ host, key: scopeKey, catalog: null }); },
      );
      return () => controller.abort();
    }, [ready, host, supported, needsCatalog, noScope, scopeKey, loaded?.host, loaded?.key]);
    if (ready && noScope) {
      return (
        <div data-spec-id="SCR-009"><div data-testid="view-trace" data-spec-id="WID-126">
          <TraceAspectDiagram onSelect={props.onSelect} />
          <div style={{ padding: "0 24px 24px" }}>
            <ModelCoverageMatrix onSelect={props.onSelect} />
          </div>
        </div></div>
      );
    }
    if (!ready || (needsCatalog && supported && host?.loadPrepared && (loaded?.host !== host || loaded?.key !== scopeKey))) return <LoadingState message="Loading diagram views…" />;
    const catalog = loaded && loaded.host === host && loaded.key === scopeKey ? loaded.catalog : null;
    const projectId = catalog?.projectId ?? "";
    const views = catalog?.fixtures.map(f => f.validation.view).filter(v => v?.projectId === projectId) ?? [];
    const traces = views.find(v => v?.traces && catalog?.fixtures.filter(f => (f.validation.view?.id ?? f.id) === v.id).length === 1);
    let selected = chosen?.projectId === projectId ? chosen : { projectId, mount: (chosen?.mount ?? 0) + 1 };
    if (props.viewMode === "trace" && traces && (chosen?.projectId !== projectId || resolved.current !== traces.id)) selected = { projectId, viewId: traces.id, mount: (chosen?.mount ?? 0) + 1 };
    if (selected !== chosen) {
      resolved.current = selected.viewId ?? null;
      setChosen(selected);
    }
    const launch: InitialView = props.viewMode === "trace"
      ? { ...(selected.viewId ? { viewId: selected.viewId } : {}), representation: "traces" }
      : selected.viewId ? { viewId: selected.viewId } : {};
    return <AtlasSession key={JSON.stringify([projectId, selected.viewId ?? null, selected.mount, supported || props.viewMode === "trace" ? traceScope.current : null])} {...props} launch={launch} supported={supported} onResolved={onResolved} bannerDismissed={bannerDismissed} dismissBanner={dismissBanner} />;
  };
}
