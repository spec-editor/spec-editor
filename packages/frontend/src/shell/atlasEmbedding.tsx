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
import { createElement, useCallback, useEffect, useMemo, useRef, useState, type ComponentType, type CSSProperties, type KeyboardEvent, type MouseEvent, type PointerEvent, type WheelEvent } from "react";
import { createPortal } from "react-dom";
import type { ViewComponentProps } from "./types";
import { useResizable } from "@/layout/useResizable";
import { pluginsState, usePluginsReady } from "./pluginLoader";
import { AtlasEditSwitch } from "./AtlasEditSwitch";
import { isUnauthorizedView } from "./unauthorizedView";
import { LoadingState } from "@/components/ui";
import { viewQuestionText } from "@/components/ViewQuestionLine";
import { TraceAspectDiagram } from "./TraceAspectDiagram";
import { ModelCoverageMatrix } from "@/views/CoverageMatrix";
import {
  create_cursor_throttle,
  normalize_dpr_point,
  project_world_cursor,
  render_team_cursors_and_focus,
  type ViewportSize,
} from "@/components/TeamModeCursors";
import {
  TeamPresenceBar,
  apply_follow_viewport,
  configure_team_host_session,
  get_team_host_session,
  is_hosted_published_viewer,
  subscribe_team_host_session,
  sync_presence_and_fallback,
  to_cursor_participants,
  toggle_follow_participant,
  type FollowState,
  type FollowTargetSnapshot,
  type TeamPresenceState,
} from "@/components/TeamPresenceBar";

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
    // @implements COM-3243 — sync live team presence, read-only fallback, and follow mode in Atlas host chrome.
    const [teamSession, setTeamSession] = useState(get_team_host_session);
    useEffect(() => subscribe_team_host_session(() => setTeamSession(get_team_host_session())), []);
    const activeSnapshotId = teamSession.snapshotId?.trim() ?? "";
    const hostedTeamViewer =
      typeof teamSession.hostedViewer === "boolean"
        ? teamSession.hostedViewer
        : typeof teamSession.transport.hostedViewer === "boolean"
          ? teamSession.transport.hostedViewer
          : is_hosted_published_viewer();
    const scopedTeamTransport = useMemo(
      () =>
        teamSession.transport.hostedViewer === hostedTeamViewer
          ? teamSession.transport
          : { ...teamSession.transport, hostedViewer: hostedTeamViewer },
      [teamSession.transport, hostedTeamViewer],
    );
    const [localTeamPresence, setLocalTeamPresence] = useState<TeamPresenceState | null>(() =>
      activeSnapshotId ? sync_presence_and_fallback(activeSnapshotId, scopedTeamTransport) : null,
    );
    useEffect(() => {
      if (!activeSnapshotId) {
        setLocalTeamPresence(null);
        return;
      }
      if (!teamSession.shellRendersBar) {
        setLocalTeamPresence(sync_presence_and_fallback(activeSnapshotId, scopedTeamTransport));
      }
    }, [activeSnapshotId, scopedTeamTransport, teamSession.shellRendersBar]);
    const teamPresence: TeamPresenceState | null = !activeSnapshotId
      ? null
      : teamSession.shellRendersBar
        ? (teamSession.presence ?? sync_presence_and_fallback(activeSnapshotId, scopedTeamTransport))
        : localTeamPresence;

    const detachHostFollow = useCallback((reason: string) => {
      const current = get_team_host_session();
      if (!current.followState.locked) return;
      configure_team_host_session({
        followState: toggle_follow_participant(current.followState, null, reason),
      });
    }, []);

    const applyHostFollowTarget = useCallback((snapshot: FollowTargetSnapshot) => {
      if (snapshot.camera) {
        const currentCamera = get_team_host_session().camera;
        if (
          currentCamera.x !== snapshot.camera.x ||
          currentCamera.y !== snapshot.camera.y ||
          currentCamera.zoom !== snapshot.camera.zoom
        ) {
          configure_team_host_session({ camera: { ...snapshot.camera } });
        }
      }
      if (snapshot.activeTab && snapshot.activeTab !== (latest.current.viewMode ?? "atlas")) {
        latest.current.setViewMode(snapshot.activeTab);
      }
      if (
        snapshot.selectedElementId !== undefined &&
        snapshot.selectedElementId !== (latest.current.selectedId ?? null)
      ) {
        latest.current.onSelect(snapshot.selectedElementId);
      }
      if (typeof snapshot.inspectorOpen === "boolean") {
        configure_team_host_session({ inspectorOpen: snapshot.inspectorOpen });
      }
    }, []);

    useEffect(() => {
      if (!activeSnapshotId || !teamPresence) return;
      const follow = teamSession.followState;
      if (!follow.locked || !follow.followingParticipantId) return;
      if (teamPresence.readOnlyFallback || teamPresence.mode !== "live") {
        configure_team_host_session({
          followState: toggle_follow_participant(follow, null, teamPresence.fallbackReason ?? "disconnected"),
        });
        return;
      }
      const target = teamPresence.participants.find(
        (p) => p.sessionId === follow.followingParticipantId,
      );
      if (!target) {
        configure_team_host_session({
          followState: toggle_follow_participant(follow, null, "participant_left"),
        });
        return;
      }
      const synced = apply_follow_viewport(follow, target);
      if (synced.syncedViewport) {
        const prev = follow.syncedViewport;
        const nextCam = synced.syncedViewport.camera;
        const prevCam = prev?.camera ?? null;
        const changed =
          !prev ||
          prev.activeTab !== synced.syncedViewport.activeTab ||
          prev.selectedElementId !== synced.syncedViewport.selectedElementId ||
          prev.inspectorOpen !== synced.syncedViewport.inspectorOpen ||
          (nextCam?.x ?? null) !== (prevCam?.x ?? null) ||
          (nextCam?.y ?? null) !== (prevCam?.y ?? null) ||
          (nextCam?.zoom ?? null) !== (prevCam?.zoom ?? null);
        if (changed) {
          configure_team_host_session({ followState: synced });
        }
        applyHostFollowTarget(synced.syncedViewport);
      }
    }, [activeSnapshotId, teamPresence, teamSession.followState, applyHostFollowTarget]);

    // The tree owns the Traces scope. Picking a card only changes the plugin's
    // inspector; reporting it as a tree selection would remount and narrow the scope.
    const onSelect = useCallback((id: string | null) => {
      const current = get_team_host_session();
      const followedSelection = current.followState.locked
        ? (current.followState.syncedViewport?.selectedElementId ?? null)
        : undefined;
      if (!(current.followState.locked && id === followedSelection)) {
        detachHostFollow("element_select");
      }
      if (latest.current.viewMode !== "trace") latest.current.onSelect(id);
    }, [detachHostFollow]);
    const onViewChange = useCallback((state: { viewId: string | null; representation: Representation }) => {
      detachHostFollow("tab_switch");
      latest.current.onResolved(state.viewId);
      const tile = state.representation === "traces" ? "trace" : "atlas";
      setAccepted({ tile, representation: state.representation });
      if (tile !== (latest.current.viewMode === "trace" ? "trace" : "atlas")) latest.current.setViewMode(tile);
    }, [detachHostFollow]);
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
    const [hostViewport, setHostViewport] = useState<ViewportSize>({ width: 900, height: 650 });
    const [viewer, setViewer] = useState<CodeViewerState | null>(null);
    useEffect(() => {
      const el = root.current;
      if (!el) return;
      const updateSize = () => {
        const rect = el.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          setHostViewport({ width: rect.width, height: rect.height });
        }
      };
      updateSize();
      const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(updateSize);
      resize?.observe(el);
      return () => resize?.disconnect();
    }, []);

    // @implements COM-3242 — throttle outbound world-space cursor updates in Atlas host chrome to 15–20 Hz.
    const sendCursorRef = useRef(teamSession.transport.sendCursor);
    sendCursorRef.current = teamSession.transport.sendCursor;
    const sendViewportRef = useRef(teamSession.transport.sendViewport);
    sendViewportRef.current = teamSession.transport.sendViewport;
    const viewportTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const localCameraRef = useRef(teamSession.camera);
    localCameraRef.current = teamSession.camera;
    const localInspectorOpenRef = useRef<boolean | null>(teamSession.inspectorOpen);
    localInspectorOpenRef.current = teamSession.inspectorOpen;
    useEffect(() => () => {
      if (viewportTimerRef.current !== null) clearTimeout(viewportTimerRef.current);
    }, []);
    const broadcastViewport = useCallback(
      (camera?: { x: number; y: number; zoom: number } | null) => {
        if (!activeSnapshotId || teamPresence?.mode !== "live" || !sendViewportRef.current) return;
        if (get_team_host_session().followState.locked) return;
        sendViewportRef.current(activeSnapshotId, {
          activeTab: tileId,
          selectedElementId: latest.current.selectedId ?? null,
          camera: camera ?? localCameraRef.current,
          inspectorOpen: localInspectorOpenRef.current,
        });
      },
      [activeSnapshotId, teamPresence?.mode, tileId],
    );
    const handleInspectorOpenChange = useCallback(
      (open: boolean) => {
        localInspectorOpenRef.current = open;
        if (!activeSnapshotId || get_team_host_session().followState.locked) return;
        configure_team_host_session({ inspectorOpen: open });
        broadcastViewport(localCameraRef.current);
      },
      [activeSnapshotId, broadcastViewport],
    );
    const handleCameraChange = useCallback(
      (nextCamera: { x: number; y: number; zoom: number }) => {
        localCameraRef.current = nextCamera;
        if (!activeSnapshotId || get_team_host_session().followState.locked) return;
        configure_team_host_session({ camera: { ...nextCamera } });
        if (viewportTimerRef.current !== null) return;
        viewportTimerRef.current = setTimeout(() => {
          viewportTimerRef.current = null;
          broadcastViewport(localCameraRef.current);
        }, 120);
      },
      [activeSnapshotId, broadcastViewport],
    );
    useEffect(() => {
      if (!activeSnapshotId || teamPresence?.mode !== "live" || teamSession.followState.locked) return;
      broadcastViewport(localCameraRef.current);
    }, [activeSnapshotId, teamPresence?.mode, teamSession.followState.locked, viewProps.selectedId, tileId, broadcastViewport]);
    const cursorThrottle = useMemo(
      () =>
        create_cursor_throttle<{ snapshotId: string; cursor: { x: number; y: number }; viewportRect: { x: number; y: number; width: number; height: number } }>((packet) => {
          sendCursorRef.current?.(packet.snapshotId, {
            cursor: packet.cursor,
            viewportRect: packet.viewportRect,
          });
        }),
      [],
    );

    const handleHostPointerMove = useCallback(
      (e: PointerEvent<HTMLDivElement>) => {
        if (!activeSnapshotId || teamPresence?.mode !== "live" || !sendCursorRef.current) return;
        const el = root.current;
        const rect = el?.getBoundingClientRect();
        const localPoint = normalize_dpr_point(
          {
            x: e.clientX - (rect?.left ?? 0),
            y: e.clientY - (rect?.top ?? 0),
          },
          1,
        );
        const projected = project_world_cursor(localPoint, teamSession.camera, hostViewport);
        cursorThrottle.push({
          snapshotId: activeSnapshotId,
          cursor: projected.cursor,
          viewportRect: projected.viewportRect,
        });
      },
      [activeSnapshotId, teamPresence?.mode, teamSession.camera, hostViewport, cursorThrottle],
    );

    const handleHostPointerDownCapture = useCallback(
      (e: PointerEvent<HTMLDivElement>) => {
        const target = e.target as HTMLElement | null;
        if (target?.closest?.('[data-testid="team-presence-bar"], button.code-location')) return;
        detachHostFollow("pan");
      },
      [detachHostFollow],
    );

    const handleHostWheelCapture = useCallback(
      (e: WheelEvent<HTMLDivElement>) => {
        detachHostFollow(e.ctrlKey || e.metaKey ? "zoom" : "pan");
      },
      [detachHostFollow],
    );

    const handleHostKeyDownCapture = useCallback(
      (e: KeyboardEvent<HTMLDivElement>) => {
        if (
          e.key === "ArrowUp" ||
          e.key === "ArrowDown" ||
          e.key === "ArrowLeft" ||
          e.key === "ArrowRight" ||
          e.key === "+" ||
          e.key === "-" ||
          e.key === "=" ||
          e.key === "PageUp" ||
          e.key === "PageDown" ||
          e.key === "Home" ||
          e.key === "End"
        ) {
          detachHostFollow("manual_navigation");
        }
      },
      [detachHostFollow],
    );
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
    const unauthorizedView = isUnauthorizedView();
    const readOnlyTeamFallback = Boolean(
      hostedTeamViewer && activeSnapshotId && teamPresence?.readOnlyFallback,
    );
    const effectiveEditingEnabled = unauthorizedView || readOnlyTeamFallback ? false : editOn;
    const handleHostFollowChange = useCallback((next: FollowState) => {
      configure_team_host_session({ followState: next });
    }, []);
    const fallbackTeamMode = hostedTeamViewer ? "static_read_only" : "offline";
    // Atlas consumes top-level chrome and toolbarContainer options.
    // @implements CON-207 — the question moves from the shell toolbar row to the Atlas breadcrumb row.
    const extra = {
      theme,
      toolbarHost,
      editingEnabled: effectiveEditingEnabled,
      chrome: "host" as const,
      viewQuestion: viewQuestionText(tileId === "trace" ? "trace" : "overview"),
      toolbarContainer: toolbarHost,
      features: { chrome: "host", inspectorStats: true },
      onSelect,
      ...(activeSnapshotId
        ? {
            teamCamera: teamSession.camera,
            teamFollowLocked: teamSession.followState.locked,
            teamInspectorOpen: teamSession.inspectorOpen,
            teamMode: teamPresence?.mode ?? fallbackTeamMode,
            onCameraChange: handleCameraChange,
            onInspectorOpenChange: handleInspectorOpenChange,
          }
        : {}),
      ...viewOptions,
    };
    const hostPresenceBar =
      activeSnapshotId && !teamSession.shellRendersBar ? (
        <TeamPresenceBar
          snapshotId={activeSnapshotId}
          transport={scopedTeamTransport}
          hostedViewer={hostedTeamViewer}
          localSessionId={teamSession.localSessionId}
          followState={teamSession.followState}
          onFollowChange={handleHostFollowChange}
          onPresenceChange={setLocalTeamPresence}
          onApplyFollowViewport={applyHostFollowTarget}
        />
      ) : null;
    return (
      <div
        ref={root}
        onClickCapture={openCodeLocation}
        onPointerMove={activeSnapshotId ? handleHostPointerMove : undefined}
        onPointerDownCapture={activeSnapshotId ? handleHostPointerDownCapture : undefined}
        onWheelCapture={activeSnapshotId ? handleHostWheelCapture : undefined}
        onKeyDownCapture={activeSnapshotId ? handleHostKeyDownCapture : undefined}
        data-testid={`view-${tileId}`}
        data-team-mode={activeSnapshotId ? (teamPresence?.mode ?? fallbackTeamMode) : undefined}
        data-follow-participant={
          activeSnapshotId && teamSession.followState.locked
            ? (teamSession.followState.followingParticipantId ?? undefined)
            : undefined
        }
        data-follow-camera={
          activeSnapshotId && teamSession.followState.locked
            ? `${teamSession.camera.x},${teamSession.camera.y},${teamSession.camera.zoom}`
            : undefined
        }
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
          {toolbarHost && hostPresenceBar && createPortal(hostPresenceBar, toolbarHost)}
          {!toolbarHost && hostPresenceBar}
          {toolbarHost && !unauthorizedView &&
            createPortal(
              <AtlasEditSwitch
                checked={effectiveEditingEnabled}
                onChange={(checked) => {
                  if (readOnlyTeamFallback) return;
                  setAtlasEditMode(checked);
                  setEditOn(checked);
                }}
              />,
              toolbarHost,
            )}
          {createElement(Inner as ComponentType<ViewComponentProps & typeof extra>, { ...viewProps, ...extra, selectedId: tileId === "trace" ? (undefined as unknown as null) : viewProps.selectedId })}
          {activeSnapshotId && teamPresence?.mode === "live" &&
            render_team_cursors_and_focus({
              participants: to_cursor_participants(teamPresence.participants),
              camera: teamSession.camera,
              viewport: hostViewport,
              currentView: tileId,
              localParticipantId: teamSession.localSessionId ?? undefined,
            })}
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
