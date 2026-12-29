// @vitest-environment jsdom
// @implements COM-3243
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  TeamPresenceBar,
  apply_follow_viewport,
  configure_team_host_session,
  create_initial_follow_state,
  create_team_websocket_transport,
  get_team_host_session,
  reset_team_host_session,
  sync_presence_and_fallback,
  toggle_follow_participant,
  type FollowTargetSnapshot,
  type TeamParticipantPresence,
  type TeamSocketTransport,
  type TeamTransportEvent,
  type WebSocketLike,
} from "@/components/TeamPresenceBar";
import { pluginsState } from "@/shell/pluginLoader";
import { withHostChrome } from "@/shell/atlasEmbedding";
import { setAtlasEditMode } from "@/shell/atlasHost";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

const originalPluginsStatus = pluginsState.status;

function resetPublishedWindowFlags() {
  const win = window as unknown as Record<string, unknown>;
  delete win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__;
  delete win.__SPEC_EDITOR_UNAUTHORIZED_VIEW__;
  delete win.__SPEC_EDITOR_AUTHORIZED_USER__;
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  pluginsState.status = "ready";
  resetPublishedWindowFlags();
  reset_team_host_session();
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  resetPublishedWindowFlags();
  reset_team_host_session();
  setAtlasEditMode(false);
  pluginsState.status = originalPluginsStatus;
  vi.restoreAllMocks();
});

describe("team_presence_follow (COM-3243)", () => {
  it("syncs participant presence per published link and falls back to read-only static viewing on disconnect, reconnect, or viewer cap", () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap-live-1";
    const participants: TeamParticipantPresence[] = [
      {
        sessionId: "viewer-1",
        displayName: "Amber Fox",
        color: "#2563EB",
        camera: { x: 10, y: 20, zoom: 1.2 },
        activeTab: "diagram",
        selectedElementId: "COM-3243",
      },
      {
        sessionId: "viewer-2",
        displayName: "Jade Heron",
        color: "#0D9488",
        camera: { x: -40, y: 80, zoom: 0.8 },
        activeTab: "coverage",
        selectedElementId: "REQ-010",
      },
    ];

    const liveState = sync_presence_and_fallback("snap-live-1", {
      status: "connected",
      participants,
      viewerCap: 12,
      latencyMs: 35,
    });
    expect(liveState.mode).toBe("live");
    expect(liveState.readOnlyFallback).toBe(false);
    expect(liveState.fallbackReason).toBeNull();
    expect(liveState.viewerCount).toBe(2);
    expect(liveState.latencyMs).toBeLessThan(200);

    const disconnected = sync_presence_and_fallback("snap-live-1", {
      status: "disconnected",
      participants,
      viewerCap: 12,
    });
    expect(disconnected.mode).toBe("static_read_only");
    expect(disconnected.readOnlyFallback).toBe(true);
    expect(disconnected.fallbackReason).toBe("disconnected");

    const reconnecting = sync_presence_and_fallback("snap-live-1", {
      status: "reconnecting",
      participants,
      viewerCap: 12,
    });
    expect(reconnecting.mode).toBe("static_read_only");
    expect(reconnecting.readOnlyFallback).toBe(true);
    expect(reconnecting.fallbackReason).toBe("reconnecting");

    const roomFull = sync_presence_and_fallback("snap-live-1", {
      status: "connected",
      participants,
      viewerCap: 1,
    });
    expect(roomFull.mode).toBe("static_read_only");
    expect(roomFull.readOnlyFallback).toBe(true);
    expect(roomFull.fallbackReason).toBe("room_full");
  });

  it("locks viewport, pan/zoom, active tab, and selected element on follow and detaches immediately on manual navigation", () => {
    const initial = create_initial_follow_state();
    expect(initial.locked).toBe(false);

    const locked = toggle_follow_participant(initial, "viewer-2");
    expect(locked.locked).toBe(true);
    expect(locked.followingParticipantId).toBe("viewer-2");
    expect(locked.detachReason).toBeNull();

    const synced = apply_follow_viewport(locked, {
      sessionId: "viewer-2",
      displayName: "Jade Heron",
      camera: { x: -40, y: 80, zoom: 1.75 },
      activeTab: "coverage",
      selectedElementId: "COM-3242",
    });
    expect(synced.syncedViewport).toEqual({
      camera: { x: -40, y: 80, zoom: 1.75 },
      activeTab: "coverage",
      selectedElementId: "COM-3242",
      inspectorOpen: null,
    });

    // Immediate detach on manual navigation (pan, zoom, tab switch, or element select)
    const detached = toggle_follow_participant(synced, "viewer-2", "manual_navigation");
    expect(detached.locked).toBe(false);
    expect(detached.followingParticipantId).toBeNull();
    expect(detached.detachReason).toBe("manual_navigation");
    expect(detached.syncedViewport).toBeNull();

    // Clicking the same avatar again toggles follow off
    const relocked = toggle_follow_participant(detached, "viewer-2");
    expect(relocked.locked).toBe(true);
    const toggledOff = toggle_follow_participant(relocked, "viewer-2");
    expect(toggledOff.locked).toBe(false);
    expect(toggledOff.detachReason).toBe("toggled_off");
  });

  it("renders avatar bar, follows a clicked participant, and falls back gracefully on websocket drop", async () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap-abc";
    let emit: ((event: TeamTransportEvent) => void) | null = null;
    const participants: TeamParticipantPresence[] = [
      {
        sessionId: "me",
        displayName: "Local Viewer",
        color: "#0D9488",
      },
      {
        sessionId: "peer-1",
        displayName: "Amber Fox",
        color: "#2563EB",
        camera: { x: 55, y: -30, zoom: 1.4 },
        activeTab: "diagram",
        selectedElementId: "COM-3243",
      },
    ];

    const transport: TeamSocketTransport = {
      status: "connected",
      participants,
      viewerCap: 12,
      latencyMs: 28,
      subscribe: (_snapshotId, listener) => {
        emit = listener;
        return () => {
          emit = null;
        };
      },
    };

    const appliedSnapshots: FollowTargetSnapshot[] = [];

    await act(async () => {
      root = createRoot(container);
      root.render(
        <TeamPresenceBar
          snapshotId="snap-abc"
          transport={transport}
          localSessionId="me"
          onApplyFollowViewport={(snapshot) => {
            appliedSnapshots.push(snapshot);
          }}
        />,
      );
    });

    const bar = container.querySelector('[data-component-id="COM-3243"]');
    expect(bar).not.toBeNull();
    expect(bar?.getAttribute("data-mode")).toBe("live");
    expect(container.querySelector('[data-testid="team-viewer-count"]')?.textContent).toBe("2 viewing");
    expect(container.querySelector('[data-testid="team-fallback-notice"]')).toBeNull();

    // Click teammate avatar to enter follow mode
    const peerBtn = container.querySelector('[data-testid="team-avatar-peer-1"]') as HTMLButtonElement | null;
    expect(peerBtn).not.toBeNull();
    await act(async () => {
      peerBtn!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    expect(peerBtn?.getAttribute("aria-pressed")).toBe("true");
    expect(container.querySelector('[data-testid="team-follow-badge"]')?.textContent).toContain("Following Amber Fox");
    expect(appliedSnapshots[appliedSnapshots.length - 1]).toEqual({
      camera: { x: 55, y: -30, zoom: 1.4 },
      activeTab: "diagram",
      selectedElementId: "COM-3243",
      inspectorOpen: null,
    });

    // Websocket drops -> graceful fallback to static read-only mode & auto-detach follow
    await act(async () => {
      emit?.({ type: "disconnect", status: "disconnected" });
    });

    expect(bar?.getAttribute("data-mode")).toBe("static_read_only");
    const fallbackNotice = container.querySelector('[data-testid="team-fallback-notice"]');
    expect(fallbackNotice).not.toBeNull();
    expect(fallbackNotice?.getAttribute("data-fallback-reason")).toBe("disconnected");
    expect(container.querySelector('[data-testid="team-follow-badge"]')).toBeNull();
  });

  it("wires TeamPresenceBar, follow mode, manual-navigation detach, and read-only fallback into Atlas host chrome", async () => {
    const win = window as unknown as Record<string, unknown>;
    win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap-host-1";
    win.__SPEC_EDITOR_AUTHORIZED_USER__ = true;
    let emit: ((event: TeamTransportEvent) => void) | null = null;
    const sentCursors: Array<{ snapshotId: string; cursor: { x: number; y: number } }> = [];
    const participants: TeamParticipantPresence[] = [
      {
        sessionId: "self",
        displayName: "Local Viewer",
        color: "var(--agent-0)",
      },
      {
        sessionId: "peer-1",
        displayName: "Amber Fox",
        color: "var(--agent-2)",
        cursor: { x: 100, y: 50 },
        camera: { x: 120, y: -60, zoom: 1.5 },
        activeTab: "trace",
        selectedElementId: "COM-3243",
        focus: {
          view: "Traces",
          diagram: "Traceability",
          elementId: "COM-3243",
        },
      },
      {
        sessionId: "peer-2",
        displayName: "Jade Heron",
        color: "var(--agent-4)",
        cursor: { x: 80, y: 40 },
        activeTab: "atlas",
        focus: {
          view: "Model",
          elementId: "COM-3242",
        },
      },
    ];

    const transport: TeamSocketTransport = {
      status: "connected",
      participants,
      viewerCap: 12,
      latencyMs: 22,
      subscribe: (_snapshotId, listener) => {
        emit = listener;
        return () => {
          emit = null;
        };
      },
      sendCursor: (snapshotId, projection) => {
        sentCursors.push({ snapshotId, cursor: projection.cursor });
      },
    };

    setAtlasEditMode(true);
    configure_team_host_session({
      snapshotId: "snap-host-1",
      transport,
      localSessionId: "self",
    });

    let innerProps: Record<string, unknown> = {};
    const Inner = (props: Record<string, unknown>) => {
      innerProps = props;
      return <div data-testid="mock-atlas-canvas">Canvas</div>;
    };
    const Wrapped = withHostChrome(Inner as never);
    const toolbarHost = document.createElement("div");
    document.body.appendChild(toolbarHost);
    const onSelect = vi.fn();
    const setViewMode = vi.fn();

    try {
      await act(async () => {
        root = createRoot(container);
        root.render(
          <Wrapped
            viewMode="atlas"
            selectedId={null}
            onSelect={onSelect}
            setViewMode={setViewMode}
            window="24h"
            toolbarHost={toolbarHost}
          />,
        );
      });

      // Presence bar is portalled into Atlas host chrome toolbar and live cursors render over view-atlas
      const bar = toolbarHost.querySelector('[data-component-id="COM-3243"]');
      expect(bar).not.toBeNull();
      expect(bar?.getAttribute("data-mode")).toBe("live");
      expect(toolbarHost.querySelector('[data-testid="team-viewer-count"]')?.textContent).toBe("3 viewing");

      const hostRoot = container.querySelector('[data-testid="view-atlas"]') as HTMLElement | null;
      expect(hostRoot).not.toBeNull();
      expect(hostRoot?.getAttribute("data-team-mode")).toBe("live");
      expect(container.querySelector('[data-component-id="COM-3242"]')).not.toBeNull();
      // peer-2 is on "atlas" -> live cursor rendered; peer-1 is on "trace" -> cross-view focus indicator rendered
      expect(container.querySelector('[data-testid="team-cursor-peer-2"]')).not.toBeNull();
      expect(container.querySelector('[data-testid="team-focus-peer-1"]')).not.toBeNull();
      expect(innerProps.editingEnabled).toBe(true);

      // Click peer-1 avatar in toolbarHost -> locks camera, activeTab, and selectedElementId
      const peerAvatar = toolbarHost.querySelector('[data-testid="team-avatar-peer-1"]') as HTMLButtonElement | null;
      expect(peerAvatar).not.toBeNull();
      await act(async () => {
        peerAvatar!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });

      expect(get_team_host_session().followState.locked).toBe(true);
      expect(get_team_host_session().followState.followingParticipantId).toBe("peer-1");
      expect(get_team_host_session().camera).toEqual({ x: 120, y: -60, zoom: 1.5 });
      expect(hostRoot?.getAttribute("data-follow-participant")).toBe("peer-1");
      expect(hostRoot?.getAttribute("data-follow-camera")).toBe("120,-60,1.5");
      expect(setViewMode).toHaveBeenCalledWith("trace");
      expect(onSelect).toHaveBeenCalledWith("COM-3243");

      // Manual wheel zoom on Atlas host chrome detaches follow mode immediately
      await act(async () => {
        hostRoot!.dispatchEvent(new WheelEvent("wheel", { bubbles: true, ctrlKey: true, deltaY: -40 }));
      });
      expect(get_team_host_session().followState.locked).toBe(false);
      expect(get_team_host_session().followState.detachReason).toBe("zoom");
      expect(hostRoot?.getAttribute("data-follow-participant")).toBeNull();

      // Re-lock follow mode, then manual pointer pan on canvas detaches immediately
      await act(async () => {
        peerAvatar!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(get_team_host_session().followState.locked).toBe(true);
      const canvasEl = container.querySelector('[data-testid="mock-atlas-canvas"]')!;
      await act(async () => {
        canvasEl.dispatchEvent(new Event("pointerdown", { bubbles: true }));
      });
      expect(get_team_host_session().followState.locked).toBe(false);
      expect(get_team_host_session().followState.detachReason).toBe("pan");

      // Re-lock follow mode, then room_full / websocket drop forces read-only static fallback
      await act(async () => {
        peerAvatar!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(get_team_host_session().followState.locked).toBe(true);

      await act(async () => {
        emit?.({ type: "room_full", status: "room_full", viewerCap: 1 });
      });

      expect(hostRoot?.getAttribute("data-team-mode")).toBe("static_read_only");
      expect(bar?.getAttribute("data-mode")).toBe("static_read_only");
      expect(toolbarHost.querySelector('[data-testid="team-fallback-notice"]')?.getAttribute("data-fallback-reason")).toBe("room_full");
      expect(get_team_host_session().followState.locked).toBe(false);
      expect(innerProps.editingEnabled).toBe(false);
      expect(container.querySelector('[data-component-id="COM-3242"]')).toBeNull();
    } finally {
      toolbarHost.remove();
    }
  });

  it("connects create_team_websocket_transport over WebSocket and falls back on room_full or close", () => {
    (window as unknown as Record<string, unknown>).__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap-ws-1";
    const listeners = new Map<string, Set<(event: unknown) => void>>();
    const sentPayloads: string[] = [];
    const fakeSocket: WebSocketLike = {
      readyState: 1,
      send: (data: string) => {
        sentPayloads.push(data);
      },
      close: () => {},
      addEventListener: (type, fn) => {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)!.add(fn);
      },
      removeEventListener: (type, fn) => {
        listeners.get(type)?.delete(fn);
      },
    };
    const fire = (type: string, event: unknown = {}) => {
      for (const fn of listeners.get(type) ?? []) fn(event);
    };

    const transport = create_team_websocket_transport({
      url: (id) => `/ws/rooms/${id}`,
      createSocket: () => fakeSocket,
      viewerCap: 4,
    });

    const received: TeamTransportEvent[] = [];
    const unsub = transport.subscribe!("snap-ws-1", (ev) => received.push(ev));

    fire("open");
    expect(transport.status).toBe("connected");

    fire("message", {
      data: JSON.stringify({
        event_type: "presence",
        latency_ms: 18,
        payload: {
          participants: [
            { session_id: "s1", display_name: "Cedar Owl", color: "var(--agent-1)" },
          ],
        },
      }),
    });
    expect(sync_presence_and_fallback("snap-ws-1", transport)).toMatchObject({
      mode: "live",
      readOnlyFallback: false,
      viewerCount: 1,
      latencyMs: 18,
    });

    transport.sendCursor!("snap-ws-1", {
      cursor: { x: 12, y: 34 },
      viewportRect: { x: 0, y: 0, width: 500, height: 300 },
    });
    expect(sentPayloads).toHaveLength(1);
    expect(JSON.parse(sentPayloads[0])).toMatchObject({
      snapshot_id: "snap-ws-1",
      event_type: "cursor",
    });

    fire("message", {
      data: JSON.stringify({ status: 429, error: "room_full", viewer_cap: 1 }),
    });
    expect(sync_presence_and_fallback("snap-ws-1", transport)).toMatchObject({
      mode: "static_read_only",
      readOnlyFallback: true,
      fallbackReason: "room_full",
    });

    fire("close");
    expect(sync_presence_and_fallback("snap-ws-1", transport)).toMatchObject({
      mode: "static_read_only",
      readOnlyFallback: true,
      fallbackReason: "disconnected",
    });

    unsub();
  });

  it("local_host_offline_team_presence: keeps local host workspace Atlas editing enabled and hides static read-only badge when presence websocket is offline", async () => {
    // Local host workspace: no hosted published-viewer window globals set.
    const localDisconnected = sync_presence_and_fallback("snap-local-1", {
      status: "disconnected",
      participants: [],
    });
    expect(localDisconnected.mode).toBe("offline");
    expect(localDisconnected.readOnlyFallback).toBe(false);
    expect(localDisconnected.fallbackReason).toBeNull();

    const localReconnecting = sync_presence_and_fallback("snap-local-1", {
      status: "reconnecting",
      participants: [],
    });
    expect(localReconnecting.mode).toBe("offline");
    expect(localReconnecting.readOnlyFallback).toBe(false);
    expect(localReconnecting.fallbackReason).toBeNull();

    let emit: ((event: TeamTransportEvent) => void) | null = null;
    const offlineTransport: TeamSocketTransport = {
      status: "disconnected",
      participants: [],
      subscribe: (_snapshotId, listener) => {
        emit = listener;
        return () => {
          emit = null;
        };
      },
    };

    setAtlasEditMode(true);
    configure_team_host_session({
      snapshotId: "snap-local-1",
      transport: offlineTransport,
      localSessionId: "local-author",
    });

    let innerProps: Record<string, unknown> = {};
    const Inner = (props: Record<string, unknown>) => {
      innerProps = props;
      return <div data-testid="mock-atlas-canvas">Canvas</div>;
    };
    const Wrapped = withHostChrome(Inner as never);
    const toolbarHost = document.createElement("div");
    document.body.appendChild(toolbarHost);

    try {
      await act(async () => {
        root = createRoot(container);
        root.render(
          <Wrapped
            viewMode="atlas"
            selectedId={null}
            onSelect={vi.fn()}
            setViewMode={vi.fn()}
            window="24h"
            toolbarHost={toolbarHost}
          />,
        );
      });

      const bar = toolbarHost.querySelector('[data-component-id="COM-3243"]');
      expect(bar).not.toBeNull();
      expect(bar?.getAttribute("data-mode")).toBe("offline");
      expect(toolbarHost.querySelector('[data-testid="team-fallback-notice"]')).toBeNull();
      expect(toolbarHost.textContent).not.toContain("Offline · read-only static view");

      const hostRoot = container.querySelector('[data-testid="view-atlas"]') as HTMLElement | null;
      expect(hostRoot).not.toBeNull();
      expect(hostRoot?.getAttribute("data-team-mode")).toBe("offline");
      expect(innerProps.editingEnabled).toBe(true);

      // Toggling the Atlas Edit switch continues to work in local host workspace while offline
      const editSwitch = toolbarHost.querySelector('[role="switch"]') as HTMLButtonElement | null;
      expect(editSwitch).not.toBeNull();
      await act(async () => {
        editSwitch!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(innerProps.editingEnabled).toBe(false);
      await act(async () => {
        editSwitch!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(innerProps.editingEnabled).toBe(true);

      // Reconnect events in local host workspace also never trigger static read-only fallback
      await act(async () => {
        emit?.({ type: "reconnect", status: "reconnecting" });
      });
      expect(toolbarHost.querySelector('[data-testid="team-fallback-notice"]')).toBeNull();
      expect(innerProps.editingEnabled).toBe(true);

      // Hosted published-link viewer still falls back to read-only static viewing and shows the badge
      act(() => root?.unmount());
      root = undefined;
      toolbarHost.innerHTML = "";
      container.innerHTML = "";
      reset_team_host_session();

      const win = window as unknown as Record<string, unknown>;
      win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__ = "snap-hosted-1";
      win.__SPEC_EDITOR_AUTHORIZED_USER__ = true;

      const hostedDisconnected = sync_presence_and_fallback("snap-hosted-1", {
        status: "disconnected",
        participants: [],
      });
      expect(hostedDisconnected.mode).toBe("static_read_only");
      expect(hostedDisconnected.readOnlyFallback).toBe(true);
      expect(hostedDisconnected.fallbackReason).toBe("disconnected");

      setAtlasEditMode(true);
      configure_team_host_session({
        snapshotId: "snap-hosted-1",
        transport: { status: "disconnected", participants: [] },
        localSessionId: "hosted-viewer",
      });

      await act(async () => {
        root = createRoot(container);
        root.render(
          <Wrapped
            viewMode="atlas"
            selectedId={null}
            onSelect={vi.fn()}
            setViewMode={vi.fn()}
            window="24h"
            toolbarHost={toolbarHost}
          />,
        );
      });

      const hostedBar = toolbarHost.querySelector('[data-component-id="COM-3243"]');
      expect(hostedBar?.getAttribute("data-mode")).toBe("static_read_only");
      const fallbackBadge = toolbarHost.querySelector('[data-testid="team-fallback-notice"]');
      expect(fallbackBadge).not.toBeNull();
      expect(fallbackBadge?.textContent).toBe("Offline · read-only static view");
      expect(container.querySelector('[data-testid="view-atlas"]')?.getAttribute("data-team-mode")).toBe("static_read_only");
      expect(innerProps.editingEnabled).toBe(false);
    } finally {
      toolbarHost.remove();
    }
  });
});
