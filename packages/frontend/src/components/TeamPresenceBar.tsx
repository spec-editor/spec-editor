"use client";

import { useEffect, useState, type JSX } from "react";
import type {
  AtlasCamera,
  Point,
  TeamCursorParticipant,
  TeammateFocus,
  WorldRect,
} from "@/components/TeamModeCursors";
import { isUnauthorizedView } from "@/shell/unauthorizedView";

export type TeamConnectionStatus =
  | "connected"
  | "connecting"
  | "reconnecting"
  | "disconnected"
  | "room_full";

export type TeamFallbackReason =
  | "disconnected"
  | "reconnecting"
  | "room_full"
  | "invalid_snapshot";

export interface TeamParticipantPresence {
  sessionId: string;
  displayName: string;
  color?: string;
  anonymous?: boolean;
  cursor?: Point | null;
  viewportRect?: WorldRect | null;
  camera?: AtlasCamera | null;
  activeTab?: string | null;
  selectedElementId?: string | null;
  inspectorOpen?: boolean | null;
  focus?: TeammateFocus | null;
}

export interface TeamTransportEvent {
  type: "presence" | "status" | "room_full" | "disconnect" | "reconnect";
  status?: TeamConnectionStatus;
  participants?: TeamParticipantPresence[];
  viewerCap?: number;
  latencyMs?: number | null;
  error?: string | null;
}

export interface TeamSocketTransport {
  status: TeamConnectionStatus;
  hostedViewer?: boolean;
  participants?: readonly TeamParticipantPresence[];
  viewerCap?: number;
  latencyMs?: number | null;
  error?: string | null;
  subscribe?: (
    snapshotId: string,
    listener: (event: TeamTransportEvent) => void,
  ) => () => void;
  sendCursor?: (
    snapshotId: string,
    projection: { cursor: Point; viewportRect: WorldRect },
  ) => void;
  sendViewport?: (
    snapshotId: string,
    viewport: {
      camera?: AtlasCamera | null;
      activeTab?: string | null;
      selectedElementId?: string | null;
      inspectorOpen?: boolean | null;
    },
  ) => void;
}

export interface WebSocketLike {
  readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  addEventListener(type: string, listener: (event: unknown) => void): void;
  removeEventListener(type: string, listener: (event: unknown) => void): void;
}

export interface TeamWebSocketOptions {
  url: string | ((snapshotId: string) => string);
  createSocket?: (url: string) => WebSocketLike;
  viewerCap?: number;
  autoReconnect?: boolean;
  hostedViewer?: boolean;
}

export interface TeamHostSessionConfig {
  snapshotId: string | null;
  transport: TeamSocketTransport;
  localSessionId: string | null;
  followState: FollowState;
  presence: TeamPresenceState | null;
  camera: AtlasCamera;
  inspectorOpen: boolean | null;
  shellRendersBar: boolean;
  hostedViewer?: boolean;
}

export interface TeamPresenceState {
  snapshotId: string;
  mode: "live" | "offline" | "static_read_only";
  readOnlyFallback: boolean;
  fallbackReason: TeamFallbackReason | null;
  status: TeamConnectionStatus;
  participants: TeamParticipantPresence[];
  viewerCount: number;
  viewerCap: number;
  latencyMs: number | null;
}

export interface FollowTargetSnapshot {
  camera: AtlasCamera | null;
  activeTab: string | null;
  selectedElementId: string | null;
  inspectorOpen: boolean | null;
}

export interface FollowState {
  followingParticipantId: string | null;
  locked: boolean;
  detachReason: string | null;
  syncedViewport: FollowTargetSnapshot | null;
}

export interface TeamPresenceBarProps {
  snapshotId: string;
  transport: TeamSocketTransport;
  hostedViewer?: boolean;
  localSessionId?: string | null;
  followState?: FollowState;
  onFollowChange?: (next: FollowState) => void;
  onPresenceChange?: (presence: TeamPresenceState) => void;
  onApplyFollowViewport?: (snapshot: FollowTargetSnapshot, participant: TeamParticipantPresence) => void;
  className?: string;
}

export const DEFAULT_TEAM_VIEWER_CAP = 12;

const AVATAR_FALLBACK_COLORS = [
  "var(--trace-type-0)",
  "var(--trace-type-1)",
  "var(--trace-type-2)",
  "var(--trace-type-3)",
  "var(--trace-type-4)",
  "var(--trace-type-5)",
  "var(--trace-type-6)",
  "var(--trace-type-7)",
  "var(--trace-type-8)",
  "var(--trace-type-9)",
] as const;

function dedupeParticipants(
  participants: readonly TeamParticipantPresence[] | undefined,
): TeamParticipantPresence[] {
  if (!participants || participants.length === 0) return [];
  const seen = new Map<string, TeamParticipantPresence>();
  for (const participant of participants) {
    if (!participant.sessionId) continue;
    seen.set(participant.sessionId, {
      ...participant,
      anonymous: participant.anonymous ?? true,
    });
  }
  return Array.from(seen.values());
}

function avatarInitials(displayName: string): string {
  const tokens = displayName.trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return "?";
  if (tokens.length === 1) return tokens[0].slice(0, 2).toUpperCase();
  return `${tokens[0][0]}${tokens[1][0]}`.toUpperCase();
}

function participantColor(participant: TeamParticipantPresence, index: number): string {
  if (participant.color && participant.color.trim().length > 0) {
    return participant.color.trim();
  }
  return AVATAR_FALLBACK_COLORS[index % AVATAR_FALLBACK_COLORS.length];
}

// @implements COM-3243
export function create_initial_follow_state(): FollowState {
  return {
    followingParticipantId: null,
    locked: false,
    detachReason: null,
    syncedViewport: null,
  };
}

// @implements COM-3243
export function is_hosted_published_viewer(): boolean {
  if (typeof window === "undefined") return false;
  const win = window as unknown as Record<string, unknown>;
  const publishedId = win.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__;
  if (typeof publishedId === "string" && publishedId.trim().length > 0) {
    return true;
  }
  if (win.__SPEC_EDITOR_UNAUTHORIZED_VIEW__ === true) {
    return true;
  }
  return isUnauthorizedView();
}

// @implements COM-3243
export function sync_presence_and_fallback(
  snapshotId: string,
  transport: TeamSocketTransport,
): TeamPresenceState {
  const normalizedId = snapshotId.trim();
  const hostedViewer =
    typeof transport.hostedViewer === "boolean"
      ? transport.hostedViewer
      : is_hosted_published_viewer();
  const viewerCap =
    typeof transport.viewerCap === "number" &&
    Number.isFinite(transport.viewerCap) &&
    transport.viewerCap >= 1
      ? Math.floor(transport.viewerCap)
      : DEFAULT_TEAM_VIEWER_CAP;
  const latencyMs =
    typeof transport.latencyMs === "number" && Number.isFinite(transport.latencyMs)
      ? transport.latencyMs
      : null;

  if (!normalizedId) {
    return {
      snapshotId: "",
      mode: hostedViewer ? "static_read_only" : "offline",
      readOnlyFallback: hostedViewer,
      fallbackReason: hostedViewer ? "invalid_snapshot" : null,
      status: "disconnected",
      participants: [],
      viewerCount: 0,
      viewerCap,
      latencyMs,
    };
  }

  const participants = dedupeParticipants(transport.participants);
  const viewerCount = participants.length;

  if (transport.status === "room_full" || viewerCount > viewerCap) {
    return {
      snapshotId: normalizedId,
      mode: hostedViewer ? "static_read_only" : "offline",
      readOnlyFallback: hostedViewer,
      fallbackReason: hostedViewer ? "room_full" : null,
      status: "room_full",
      participants: participants.slice(0, viewerCap),
      viewerCount,
      viewerCap,
      latencyMs,
    };
  }

  if (transport.status === "reconnecting") {
    return {
      snapshotId: normalizedId,
      mode: hostedViewer ? "static_read_only" : "offline",
      readOnlyFallback: hostedViewer,
      fallbackReason: hostedViewer ? "reconnecting" : null,
      status: "reconnecting",
      participants,
      viewerCount,
      viewerCap,
      latencyMs,
    };
  }

  if (transport.status === "disconnected" || transport.status === "connecting") {
    return {
      snapshotId: normalizedId,
      mode: hostedViewer ? "static_read_only" : "offline",
      readOnlyFallback: hostedViewer,
      fallbackReason: hostedViewer ? "disconnected" : null,
      status: transport.status,
      participants,
      viewerCount,
      viewerCap,
      latencyMs,
    };
  }

  return {
    snapshotId: normalizedId,
    mode: "live",
    readOnlyFallback: false,
    fallbackReason: null,
    status: "connected",
    participants,
    viewerCount,
    viewerCap,
    latencyMs,
  };
}

// @implements COM-3243
export function toggle_follow_participant(
  state: FollowState,
  participantId: string | null,
  reason?: string,
): FollowState {
  if (
    participantId === null ||
    participantId.trim().length === 0 ||
    reason === "manual_navigation" ||
    reason === "pan" ||
    reason === "zoom" ||
    reason === "tab_switch" ||
    reason === "element_select"
  ) {
    return {
      followingParticipantId: null,
      locked: false,
      detachReason: reason ?? "manual_navigation",
      syncedViewport: null,
    };
  }

  if (state.locked && state.followingParticipantId === participantId) {
    return {
      followingParticipantId: null,
      locked: false,
      detachReason: reason ?? "toggled_off",
      syncedViewport: null,
    };
  }

  return {
    followingParticipantId: participantId,
    locked: true,
    detachReason: null,
    syncedViewport: state.syncedViewport,
  };
}

// @implements COM-3243
export function apply_follow_viewport(
  state: FollowState,
  participant: TeamParticipantPresence | null,
): FollowState {
  if (!state.locked || !state.followingParticipantId) {
    return state;
  }
  if (!participant || participant.sessionId !== state.followingParticipantId) {
    return state;
  }
  return {
    ...state,
    syncedViewport: {
      camera: participant.camera ? { ...participant.camera } : null,
      activeTab: participant.activeTab ?? null,
      selectedElementId: participant.selectedElementId ?? null,
      inspectorOpen: typeof participant.inspectorOpen === "boolean" ? participant.inspectorOpen : null,
    },
  };
}

// @implements COM-3243
export function to_cursor_participants(
  participants: readonly TeamParticipantPresence[],
): TeamCursorParticipant[] {
  return participants.map((participant) => ({
    id: participant.sessionId,
    displayName: participant.displayName,
    color: participant.color,
    cursor: participant.cursor ?? null,
    viewportRect: participant.viewportRect ?? null,
    focus: participant.focus ?? (
      participant.selectedElementId || participant.activeTab
        ? {
            view: participant.activeTab ?? null,
            elementId: participant.selectedElementId ?? null,
          }
        : null
    ),
    activeView: participant.activeTab ?? null,
  }));
}

function normalizeWireParticipant(raw: Record<string, unknown>): TeamParticipantPresence | null {
  const sessionId =
    typeof raw.sessionId === "string"
      ? raw.sessionId
      : typeof raw.session_id === "string"
        ? raw.session_id
        : "";
  if (!sessionId) return null;
  const displayName =
    typeof raw.displayName === "string" && raw.displayName
      ? raw.displayName
      : typeof raw.display_name === "string" && raw.display_name
        ? raw.display_name
        : "Guest";
  return {
    sessionId,
    displayName,
    color: typeof raw.color === "string" ? raw.color : undefined,
    anonymous: typeof raw.anonymous === "boolean" ? raw.anonymous : true,
    cursor: (raw.cursor as Point | null | undefined) ?? null,
    viewportRect: (raw.viewportRect as WorldRect | null | undefined) ?? null,
    camera: (raw.camera as AtlasCamera | null | undefined) ?? null,
    activeTab: typeof raw.activeTab === "string" ? raw.activeTab : null,
    selectedElementId:
      typeof raw.selectedElementId === "string" ? raw.selectedElementId : null,
    inspectorOpen:
      typeof raw.inspectorOpen === "boolean" ? raw.inspectorOpen : null,
    focus: (raw.focus as TeammateFocus | null | undefined) ?? null,
  };
}

// @implements COM-3243
export function create_team_websocket_transport(
  options: TeamWebSocketOptions,
): TeamSocketTransport {
  let activeSocket: WebSocketLike | null = null;
  const participantMap = new Map<string, TeamParticipantPresence>();

  const transport: TeamSocketTransport = {
    status: "connecting",
    ...(typeof options.hostedViewer === "boolean" ? { hostedViewer: options.hostedViewer } : {}),
    participants: [],
    viewerCap: options.viewerCap ?? DEFAULT_TEAM_VIEWER_CAP,
    latencyMs: null,
    error: null,
    subscribe(snapshotId, listener) {
      const targetUrl =
        typeof options.url === "function" ? options.url(snapshotId) : options.url;
      let socket: WebSocketLike;
      try {
        socket = options.createSocket
          ? options.createSocket(targetUrl)
          : (new WebSocket(targetUrl) as unknown as WebSocketLike);
      } catch (err) {
        transport.status = "disconnected";
        transport.error = err instanceof Error ? err.message : "websocket_unavailable";
        listener({
          type: "disconnect",
          status: "disconnected",
          error: transport.error,
        });
        return () => {};
      }
      activeSocket = socket;

      const onOpen = () => {
        transport.status = "connected";
        transport.error = null;
        listener({
          type: "status",
          status: "connected",
          participants: Array.from(participantMap.values()),
        });
      };

      const onMessage = (rawEvent: unknown) => {
        const dataField = (rawEvent as { data?: unknown })?.data;
        if (typeof dataField !== "string") return;
        let msg: Record<string, unknown>;
        try {
          const parsed: unknown = JSON.parse(dataField);
          if (!parsed || typeof parsed !== "object") return;
          msg = parsed as Record<string, unknown>;
        } catch {
          return;
        }

        if (
          msg.error === "room_full" ||
          msg.type === "room_full" ||
          msg.status === 429
        ) {
          const cap =
            typeof msg.viewer_cap === "number"
              ? msg.viewer_cap
              : typeof msg.viewerCap === "number"
                ? msg.viewerCap
                : transport.viewerCap;
          transport.status = "room_full";
          transport.viewerCap = cap;
          listener({
            type: "room_full",
            status: "room_full",
            viewerCap: cap,
            participants: Array.from(participantMap.values()),
          });
          return;
        }

        const payload =
          msg.payload && typeof msg.payload === "object"
            ? (msg.payload as Record<string, unknown>)
            : msg;
        const rawList = Array.isArray(payload.participants)
          ? payload.participants
          : Array.isArray(msg.participants)
            ? msg.participants
            : null;
        if (rawList) {
          participantMap.clear();
          for (const item of rawList) {
            if (item && typeof item === "object") {
              const norm = normalizeWireParticipant(item as Record<string, unknown>);
              if (norm) participantMap.set(norm.sessionId, norm);
            }
          }
        }

        const senderId =
          typeof msg.session_id === "string"
            ? msg.session_id
            : typeof msg.sessionId === "string"
              ? msg.sessionId
              : "";
        const eventType =
          typeof msg.event_type === "string"
            ? msg.event_type
            : typeof msg.type === "string"
              ? msg.type
              : "";
        if (senderId && (eventType === "cursor" || eventType === "viewport" || eventType === "focus")) {
          const existing = participantMap.get(senderId) ?? {
            sessionId: senderId,
            displayName:
              typeof msg.display_name === "string" ? msg.display_name : "Guest",
            color: typeof msg.color === "string" ? msg.color : undefined,
            anonymous: true,
          };
          const updated: TeamParticipantPresence = {
            ...existing,
            ...(payload.cursor !== undefined ? { cursor: payload.cursor as Point | null } : {}),
            ...(payload.viewportRect !== undefined
              ? { viewportRect: payload.viewportRect as WorldRect | null }
              : {}),
            ...(payload.camera !== undefined
              ? { camera: payload.camera as AtlasCamera | null }
              : {}),
            ...(typeof payload.activeTab === "string" ? { activeTab: payload.activeTab } : {}),
            ...(payload.selectedElementId !== undefined
              ? { selectedElementId: payload.selectedElementId as string | null }
              : {}),
            ...(typeof payload.inspectorOpen === "boolean"
              ? { inspectorOpen: payload.inspectorOpen }
              : {}),
            ...(payload.focus !== undefined
              ? { focus: payload.focus as TeammateFocus | null }
              : {}),
          };
          participantMap.set(senderId, updated);
        }

        const participants = Array.from(participantMap.values());
        const latencyMs =
          typeof msg.latency_ms === "number"
            ? msg.latency_ms
            : typeof msg.latencyMs === "number"
              ? msg.latencyMs
              : transport.latencyMs ?? null;
        transport.status = "connected";
        transport.participants = participants;
        transport.latencyMs = latencyMs;
        listener({
          type: "presence",
          status: "connected",
          participants,
          latencyMs,
        });
      };

      const onCloseOrError = () => {
        const nextStatus: TeamConnectionStatus = options.autoReconnect
          ? "reconnecting"
          : "disconnected";
        transport.status = nextStatus;
        listener({
          type: options.autoReconnect ? "reconnect" : "disconnect",
          status: nextStatus,
          participants: Array.from(participantMap.values()),
        });
      };

      socket.addEventListener("open", onOpen);
      socket.addEventListener("message", onMessage);
      socket.addEventListener("close", onCloseOrError);
      socket.addEventListener("error", onCloseOrError);

      return () => {
        socket.removeEventListener("open", onOpen);
        socket.removeEventListener("message", onMessage);
        socket.removeEventListener("close", onCloseOrError);
        socket.removeEventListener("error", onCloseOrError);
        if (activeSocket === socket) activeSocket = null;
        socket.close();
      };
    },
    sendCursor(snapshotId, projection) {
      if (!activeSocket || activeSocket.readyState !== 1 || transport.status !== "connected") {
        return;
      }
      activeSocket.send(
        JSON.stringify({
          snapshot_id: snapshotId,
          event_type: "cursor",
          payload: projection,
        }),
      );
    },
    sendViewport(snapshotId, viewport) {
      if (!activeSocket || activeSocket.readyState !== 1 || transport.status !== "connected") {
        return;
      }
      activeSocket.send(
        JSON.stringify({
          snapshot_id: snapshotId,
          event_type: "viewport",
          payload: viewport,
        }),
      );
    },
  };

  return transport;
}

const DEFAULT_DISCONNECTED_TRANSPORT: TeamSocketTransport = {
  status: "disconnected",
  participants: [],
};

const DEFAULT_CAMERA: AtlasCamera = { x: 0, y: 0, zoom: 1 };

function createDefaultHostSession(): TeamHostSessionConfig {
  return {
    snapshotId: null,
    transport: DEFAULT_DISCONNECTED_TRANSPORT,
    localSessionId: null,
    followState: create_initial_follow_state(),
    presence: null,
    camera: { ...DEFAULT_CAMERA },
    inspectorOpen: null,
    shellRendersBar: false,
    hostedViewer: undefined,
  };
}

let teamHostSession: TeamHostSessionConfig = createDefaultHostSession();
const teamHostListeners = new Set<() => void>();

function emitTeamHostSession(): void {
  for (const listener of [...teamHostListeners]) {
    listener();
  }
}

// @implements COM-3243
export function get_team_host_session(): TeamHostSessionConfig {
  return teamHostSession;
}

// @implements COM-3243
export function configure_team_host_session(
  patch: Partial<TeamHostSessionConfig>,
): TeamHostSessionConfig {
  teamHostSession = {
    ...teamHostSession,
    ...patch,
  };
  emitTeamHostSession();
  return teamHostSession;
}

// @implements COM-3243
export function reset_team_host_session(): void {
  teamHostSession = createDefaultHostSession();
  emitTeamHostSession();
}

// @implements COM-3243
export function subscribe_team_host_session(listener: () => void): () => void {
  teamHostListeners.add(listener);
  return () => {
    teamHostListeners.delete(listener);
  };
}

function fallbackLabel(reason: TeamFallbackReason | null): string {
  switch (reason) {
    case "room_full":
      return "Room full · read-only static view";
    case "reconnecting":
      return "Reconnecting · read-only static view";
    case "invalid_snapshot":
      return "Snapshot unavailable · read-only static view";
    default:
      return "Offline · read-only static view";
  }
}

// @implements COM-3243
export function TeamPresenceBar(props: TeamPresenceBarProps): JSX.Element {
  const {
    snapshotId,
    transport,
    hostedViewer: hostedViewerProp,
    localSessionId = null,
    followState: controlledFollow,
    onFollowChange,
    onPresenceChange,
    onApplyFollowViewport,
    className,
  } = props;

  const effectiveHostedViewer =
    typeof hostedViewerProp === "boolean"
      ? hostedViewerProp
      : typeof transport.hostedViewer === "boolean"
        ? transport.hostedViewer
        : is_hosted_published_viewer();

  const withViewerScope = (source: TeamSocketTransport): TeamSocketTransport =>
    source.hostedViewer === effectiveHostedViewer
      ? source
      : { ...source, hostedViewer: effectiveHostedViewer };

  const [presence, setPresence] = useState<TeamPresenceState>(() =>
    sync_presence_and_fallback(snapshotId, withViewerScope(transport)),
  );
  const [internalFollow, setInternalFollow] = useState<FollowState>(create_initial_follow_state);
  const follow = controlledFollow ?? internalFollow;

  const updatePresence = (next: TeamPresenceState) => {
    setPresence(next);
    onPresenceChange?.(next);
  };

  const updateFollow = (next: FollowState) => {
    if (!controlledFollow) {
      setInternalFollow(next);
    }
    onFollowChange?.(next);
  };

  useEffect(() => {
    const initial = sync_presence_and_fallback(snapshotId, withViewerScope(transport));
    updatePresence(initial);
    if (!transport.subscribe || !snapshotId.trim()) return undefined;

    let currentTransport: TeamSocketTransport = withViewerScope({ ...transport });
    return transport.subscribe(snapshotId, (event) => {
      const nextStatus: TeamConnectionStatus =
        event.type === "room_full"
          ? "room_full"
          : event.type === "disconnect"
            ? "disconnected"
            : event.type === "reconnect"
              ? "reconnecting"
              : (event.status ?? currentTransport.status);
      currentTransport = {
        ...currentTransport,
        hostedViewer: effectiveHostedViewer,
        status: nextStatus,
        participants: event.participants ?? currentTransport.participants,
        viewerCap: event.viewerCap ?? currentTransport.viewerCap,
        latencyMs: event.latencyMs !== undefined ? event.latencyMs : currentTransport.latencyMs,
        error: event.error !== undefined ? event.error : currentTransport.error,
      };
      updatePresence(sync_presence_and_fallback(snapshotId, currentTransport));
    });
  }, [snapshotId, transport, effectiveHostedViewer]);

  useEffect(() => {
    if (!follow.locked || !follow.followingParticipantId) return;
    if (presence.readOnlyFallback || presence.mode !== "live") {
      updateFollow(toggle_follow_participant(follow, null, presence.fallbackReason ?? "disconnected"));
      return;
    }
    const target = presence.participants.find(
      (participant) => participant.sessionId === follow.followingParticipantId,
    );
    if (!target) {
      updateFollow(toggle_follow_participant(follow, null, "participant_left"));
      return;
    }
    const synced = apply_follow_viewport(follow, target);
    if (synced.syncedViewport) {
      onApplyFollowViewport?.(synced.syncedViewport, target);
    }
  }, [presence, follow.locked, follow.followingParticipantId]);

  const followedParticipant = follow.followingParticipantId
    ? presence.participants.find((p) => p.sessionId === follow.followingParticipantId) ?? null
    : null;

  const followDisabled = presence.readOnlyFallback || presence.mode !== "live";

  const handleAvatarClick = (participant: TeamParticipantPresence) => {
    if (followDisabled) return;
    const toggled = toggle_follow_participant(follow, participant.sessionId);
    const synced = toggled.locked ? apply_follow_viewport(toggled, participant) : toggled;
    updateFollow(synced);
    if (synced.locked && synced.syncedViewport) {
      onApplyFollowViewport?.(synced.syncedViewport, participant);
    }
  };

  const handleDetach = () => {
    updateFollow(toggle_follow_participant(follow, null, "manual_navigation"));
  };

  return (
    <div
      className={className ? `team-presence-bar ${className}` : "team-presence-bar"}
      data-component-id="COM-3243"
      data-testid="team-presence-bar"
      data-mode={presence.mode}
      data-snapshot-id={presence.snapshotId}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "8px",
        padding: "2px 8px",
        borderRadius: "999px",
        backgroundColor: "var(--bg-panel)",
        border: "1px solid var(--border)",
        color: "var(--text)",
        fontSize: "12px",
      }}
    >
      <span
        className="team-viewer-count"
        data-testid="team-viewer-count"
        style={{ fontWeight: 600, whiteSpace: "nowrap" }}
      >
        {presence.viewerCount} viewing
      </span>

      <div
        className="team-avatar-list"
        role="group"
        aria-label="Live viewers"
        style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}
      >
        {presence.participants.map((participant, index) => {
          const isLocal = participant.sessionId === localSessionId;
          const isFollowing = follow.locked && follow.followingParticipantId === participant.sessionId;
          const color = participantColor(participant, index);
          return (
            <button
              key={participant.sessionId}
              type="button"
              className="team-avatar-btn"
              data-testid={`team-avatar-${participant.sessionId}`}
              aria-pressed={isFollowing}
              aria-label={`Follow ${participant.displayName}`}
              title={
                isLocal
                  ? `${participant.displayName} (You)`
                  : isFollowing
                    ? `Following ${participant.displayName} — click to stop`
                    : `Follow ${participant.displayName}`
              }
              disabled={followDisabled || isLocal}
              onClick={() => handleAvatarClick(participant)}
              style={{
                width: "24px",
                height: "24px",
                borderRadius: "50%",
                border: isFollowing ? "2px solid var(--accent)" : `2px solid ${color}`,
                backgroundColor: color,
                color: "var(--on-accent)",
                fontSize: "10px",
                fontWeight: 700,
                cursor: followDisabled || isLocal ? "default" : "pointer",
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                padding: 0,
              }}
            >
              {avatarInitials(participant.displayName)}
            </button>
          );
        })}
      </div>

      {follow.locked && followedParticipant && (
        <span
          className="team-follow-badge"
          data-testid="team-follow-badge"
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: "4px",
            padding: "1px 6px",
            borderRadius: "999px",
            backgroundColor: "var(--accent)",
            color: "var(--on-accent)",
            fontSize: "11px",
          }}
        >
          <span>Following {followedParticipant.displayName}</span>
          <button
            type="button"
            data-testid="team-follow-detach"
            aria-label="Stop following"
            onClick={handleDetach}
            style={{
              background: "transparent",
              border: "none",
              color: "inherit",
              cursor: "pointer",
              padding: "0 2px",
              fontWeight: 700,
            }}
          >
            ×
          </button>
        </span>
      )}

      {effectiveHostedViewer && presence.readOnlyFallback && (
        <span
          className="team-fallback-notice"
          role="status"
          data-testid="team-fallback-notice"
          data-fallback-reason={presence.fallbackReason ?? "disconnected"}
          style={{
            padding: "1px 6px",
            borderRadius: "999px",
            backgroundColor: "var(--warning-soft-bg)",
            color: "var(--warning-soft-text)",
            fontSize: "11px",
            whiteSpace: "nowrap",
          }}
        >
          {fallbackLabel(presence.fallbackReason)}
        </span>
      )}
    </div>
  );
}
