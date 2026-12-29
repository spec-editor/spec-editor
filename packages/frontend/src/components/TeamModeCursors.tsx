"use client";

import type { JSX } from "react";

export interface Point {
  x: number;
  y: number;
}

export interface AtlasCamera extends Point {
  zoom: number;
}

export interface ViewportSize {
  width: number;
  height: number;
}

export interface WorldRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WorldCursorProjection {
  cursor: Point;
  viewportRect: WorldRect;
}

export interface TeammateFocus {
  diagram?: string | null;
  view?: string | null;
  elementId?: string | null;
  elementLabel?: string | null;
}

export interface TeamCursorParticipant {
  id: string;
  displayName: string;
  color?: string;
  cursor?: Point | null;
  viewportRect?: WorldRect | null;
  focus?: TeammateFocus | null;
  activeView?: string | null;
}

export interface TeamCursorsProps {
  participants: TeamCursorParticipant[];
  camera: AtlasCamera;
  viewport: ViewportSize;
  currentView?: string;
  localParticipantId?: string;
  transitionMs?: number;
  focusAnchors?: Record<string, Point>;
}

export interface CursorThrottle<T> {
  push(payload: T, nowMs?: number): boolean;
  flush(nowMs?: number): boolean;
  reset(): void;
  readonly intervalMs: number;
}

/** 20 Hz upper bound (50 ms) and ~15 Hz lower bound (67 ms) for outbound cursor updates. */
export const MIN_CURSOR_INTERVAL_MS = 50;
export const MAX_CURSOR_INTERVAL_MS = 67;
export const DEFAULT_CURSOR_INTERVAL_MS = 50;

const TEAM_CURSOR_PALETTE = [
  "var(--agent-0)",
  "var(--agent-1)",
  "var(--agent-2)",
  "var(--agent-3)",
  "var(--agent-4)",
  "var(--agent-5)",
  "var(--agent-6)",
  "var(--agent-7)",
] as const;

function safeZoom(zoom: number): number {
  return Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
}

function safeDpr(dpr: number): number {
  return Number.isFinite(dpr) && dpr > 0 ? dpr : 1;
}

function hashParticipantId(id: string): number {
  let hash = 0;
  for (let i = 0; i < id.length; i += 1) {
    hash = (hash * 31 + id.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

function resolveParticipantColor(participant: TeamCursorParticipant): string {
  const custom = participant.color?.trim();
  if (custom) {
    return custom;
  }
  return TEAM_CURSOR_PALETTE[hashParticipantId(participant.id) % TEAM_CURSOR_PALETTE.length];
}

function formatFocusSummary(focus: TeammateFocus): string {
  const parts: string[] = [];
  if (focus.view) {
    parts.push(focus.view);
  }
  if (focus.diagram && focus.diagram !== focus.view) {
    parts.push(focus.diagram);
  }
  const elementText = focus.elementLabel || focus.elementId;
  if (elementText) {
    parts.push(elementText);
  }
  return parts.join(" · ");
}

function hasFocus(focus: TeammateFocus | null | undefined): focus is TeammateFocus {
  if (!focus) {
    return false;
  }
  return Boolean(focus.diagram || focus.view || focus.elementId || focus.elementLabel);
}

// @implements COM-3242
export function normalize_dpr_point(physicalPoint: Point, dpr = 1): Point {
  const scale = safeDpr(dpr);
  return {
    x: physicalPoint.x / scale,
    y: physicalPoint.y / scale,
  };
}

// @implements COM-3242
export function project_world_cursor(
  screenPoint: { x: number; y: number },
  camera: { x: number; y: number; zoom: number },
  viewport: { width: number; height: number },
): {
  cursor: { x: number; y: number };
  viewportRect: { x: number; y: number; width: number; height: number };
} {
  const zoom = safeZoom(camera.zoom);
  return {
    cursor: {
      x: (screenPoint.x - camera.x) / zoom,
      y: (screenPoint.y - camera.y) / zoom,
    },
    viewportRect: {
      x: -camera.x / zoom,
      y: -camera.y / zoom,
      width: viewport.width / zoom,
      height: viewport.height / zoom,
    },
  };
}

// @implements COM-3242
export function world_to_screen_cursor(worldPoint: Point, camera: AtlasCamera): Point {
  const zoom = safeZoom(camera.zoom);
  return {
    x: worldPoint.x * zoom + camera.x,
    y: worldPoint.y * zoom + camera.y,
  };
}

// @implements COM-3242
export function world_to_screen_viewport(worldRect: WorldRect, camera: AtlasCamera): WorldRect {
  const zoom = safeZoom(camera.zoom);
  return {
    x: worldRect.x * zoom + camera.x,
    y: worldRect.y * zoom + camera.y,
    width: worldRect.width * zoom,
    height: worldRect.height * zoom,
  };
}

// @implements COM-3242
export function create_cursor_throttle<T>(
  emit: (payload: T) => void,
  options?: { intervalMs?: number },
): CursorThrottle<T> {
  const requested = options?.intervalMs ?? DEFAULT_CURSOR_INTERVAL_MS;
  const intervalMs = Math.min(
    MAX_CURSOR_INTERVAL_MS,
    Math.max(MIN_CURSOR_INTERVAL_MS, Number.isFinite(requested) ? requested : DEFAULT_CURSOR_INTERVAL_MS),
  );
  let lastEmitMs: number | null = null;
  let pending: T | null = null;
  let hasPending = false;

  return {
    intervalMs,
    push(payload: T, nowMs = Date.now()): boolean {
      if (lastEmitMs === null || nowMs - lastEmitMs >= intervalMs) {
        lastEmitMs = nowMs;
        pending = null;
        hasPending = false;
        emit(payload);
        return true;
      }
      pending = payload;
      hasPending = true;
      return false;
    },
    flush(nowMs = Date.now()): boolean {
      if (!hasPending || pending === null) {
        return false;
      }
      if (lastEmitMs !== null && nowMs - lastEmitMs < intervalMs) {
        return false;
      }
      const next = pending;
      lastEmitMs = nowMs;
      pending = null;
      hasPending = false;
      emit(next);
      return true;
    },
    reset(): void {
      lastEmitMs = null;
      pending = null;
      hasPending = false;
    },
  };
}

// @implements COM-3242
export function render_team_cursors_and_focus(props: TeamCursorsProps): JSX.Element {
  const {
    participants,
    camera,
    viewport,
    currentView = "atlas",
    localParticipantId,
    transitionMs = 60,
    focusAnchors,
  } = props;

  const remoteParticipants = participants.filter((p) => p.id !== localParticipantId);
  const focusedParticipants = remoteParticipants.filter((p) => hasFocus(p.focus));

  return (
    <div
      className="team-mode-cursors-layer"
      data-component-id="COM-3242"
      data-testid="team-mode-cursors-layer"
      data-view={currentView}
      data-viewport-width={viewport.width}
      data-viewport-height={viewport.height}
      aria-label="Live teammate cursors and focus indicators"
      style={{
        position: "absolute",
        inset: 0,
        pointerEvents: "none",
        overflow: "hidden",
      }}
    >
      {remoteParticipants.map((participant) => {
        const color = resolveParticipantColor(participant);
        const onCurrentView = !participant.activeView || participant.activeView === currentView;
        const screenCursor =
          onCurrentView && participant.cursor
            ? world_to_screen_cursor(participant.cursor, camera)
            : null;
        const screenViewport =
          onCurrentView && participant.viewportRect
            ? world_to_screen_viewport(participant.viewportRect, camera)
            : null;
        const focusAnchorWorld =
          onCurrentView && participant.focus?.elementId && focusAnchors
            ? focusAnchors[participant.focus.elementId]
            : undefined;
        const focusAnchorScreen = focusAnchorWorld
          ? world_to_screen_cursor(focusAnchorWorld, camera)
          : null;

        return (
          <div key={participant.id} data-testid={`team-participant-layer-${participant.id}`}>
            {screenViewport && (
              <div
                className="team-remote-viewport"
                data-testid={`team-viewport-${participant.id}`}
                data-participant-id={participant.id}
                style={{
                  position: "absolute",
                  left: `${screenViewport.x}px`,
                  top: `${screenViewport.y}px`,
                  width: `${screenViewport.width}px`,
                  height: `${screenViewport.height}px`,
                  border: `1px dashed ${color}`,
                  borderRadius: "var(--radius-sm)",
                  opacity: 0.45,
                  transition: `left ${transitionMs}ms linear, top ${transitionMs}ms linear, width ${transitionMs}ms linear, height ${transitionMs}ms linear`,
                }}
              />
            )}

            {focusAnchorScreen && (
              <div
                className="team-focus-anchor"
                data-testid={`team-focus-anchor-${participant.id}`}
                data-focus-element={participant.focus?.elementId ?? undefined}
                style={{
                  position: "absolute",
                  left: 0,
                  top: 0,
                  transform: `translate3d(${focusAnchorScreen.x}px, ${focusAnchorScreen.y}px, 0)`,
                  border: `2px solid ${color}`,
                  borderRadius: "var(--radius-sm)",
                  width: "14px",
                  height: "14px",
                  marginLeft: "-7px",
                  marginTop: "-7px",
                  opacity: 0.8,
                }}
              />
            )}

            {screenCursor && participant.cursor && (
              <div
                className="team-live-cursor"
                data-testid={`team-cursor-${participant.id}`}
                data-participant-id={participant.id}
                data-participant-color={color}
                data-world-x={participant.cursor.x}
                data-world-y={participant.cursor.y}
                data-screen-x={screenCursor.x}
                data-screen-y={screenCursor.y}
                style={{
                  position: "absolute",
                  left: 0,
                  top: 0,
                  transform: `translate3d(${screenCursor.x}px, ${screenCursor.y}px, 0)`,
                  transition: `transform ${transitionMs}ms linear`,
                  willChange: "transform",
                  display: "inline-flex",
                  alignItems: "flex-start",
                  gap: "4px",
                }}
              >
                <svg
                  width="14"
                  height="16"
                  viewBox="0 0 14 16"
                  aria-hidden="true"
                  style={{ flexShrink: 0 }}
                >
                  <path
                    d="M1 1 L13 7.5 L7.5 9.2 L5.2 14.5 Z"
                    fill={color}
                    stroke="var(--surface-white)"
                    strokeWidth="1.2"
                  />
                </svg>
                <span
                  className="team-live-cursor-label"
                  data-testid={`team-cursor-label-${participant.id}`}
                  style={{
                    backgroundColor: color,
                    color: "var(--on-accent)",
                    fontSize: "11px",
                    fontWeight: 600,
                    lineHeight: 1.2,
                    padding: "2px 6px",
                    borderRadius: "var(--radius-sm)",
                    whiteSpace: "nowrap",
                  }}
                >
                  {participant.displayName}
                </span>
              </div>
            )}
          </div>
        );
      })}

      {focusedParticipants.length > 0 && (
        <div
          className="team-focus-indicators"
          data-testid="team-focus-indicators"
          role="status"
          aria-live="polite"
          style={{
            position: "absolute",
            right: "12px",
            bottom: "12px",
            display: "flex",
            flexDirection: "column",
            gap: "4px",
            alignItems: "flex-end",
          }}
        >
          {focusedParticipants.map((participant) => {
            const color = resolveParticipantColor(participant);
            const focus = participant.focus!;
            const summary = formatFocusSummary(focus);
            return (
              <div
                key={participant.id}
                className="team-focus-badge"
                data-testid={`team-focus-${participant.id}`}
                data-participant-id={participant.id}
                data-focus-diagram={focus.diagram ?? undefined}
                data-focus-view={focus.view ?? undefined}
                data-focus-element={focus.elementId ?? undefined}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: "6px",
                  padding: "3px 8px",
                  borderRadius: "var(--radius-sm)",
                  backgroundColor: "var(--bg-panel)",
                  border: `1px solid ${color}`,
                  color: "var(--text)",
                  fontSize: "11px",
                  lineHeight: 1.3,
                  opacity: 0.92,
                }}
              >
                <span
                  aria-hidden="true"
                  style={{
                    width: "7px",
                    height: "7px",
                    borderRadius: "50%",
                    backgroundColor: color,
                    flexShrink: 0,
                  }}
                />
                <strong>{participant.displayName}</strong>
                <span>{summary}</span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export const TeamModeCursors = render_team_cursors_and_focus;
