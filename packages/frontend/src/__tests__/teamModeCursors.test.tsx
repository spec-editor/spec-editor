// @vitest-environment jsdom
// @implements COM-3242
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  create_cursor_throttle,
  normalize_dpr_point,
  project_world_cursor,
  render_team_cursors_and_focus,
  world_to_screen_cursor,
  world_to_screen_viewport,
  type AtlasCamera,
  type TeamCursorParticipant,
  type ViewportSize,
} from "@/components/TeamModeCursors";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
  vi.restoreAllMocks();
});

describe("team_mode_cursors (COM-3242)", () => {
  it("projects cursor and viewport rectangle into Atlas world space matching scene and visibility math", () => {
    const camera: AtlasCamera = { x: 120, y: -80, zoom: 2 };
    const viewport: ViewportSize = { width: 1000, height: 600 };
    const screenPoint = { x: 520, y: 220 };

    const projected = project_world_cursor(screenPoint, camera, viewport);

    // Matches plugins/atlas/src/atlas/scene.ts:37 and plugins/atlas/src/atlas/visibility.ts:15:
    // worldRect = { x: -camera.x / zoom, y: -camera.y / zoom, width: viewport.width / zoom, height: viewport.height / zoom }
    expect(projected.cursor).toEqual({ x: 200, y: 150 });
    expect(projected.viewportRect).toEqual({
      x: -60,
      y: 40,
      width: 500,
      height: 300,
    });

    // Inverse mapping restores exact local screen coordinates
    expect(world_to_screen_cursor(projected.cursor, camera)).toEqual(screenPoint);
    expect(world_to_screen_viewport(projected.viewportRect, camera)).toEqual({
      x: 0,
      y: 0,
      width: viewport.width,
      height: viewport.height,
    });
  });

  it("maintains cross-DPR, cross-viewport, and cross-zoom invariance for shared world coordinates", () => {
    const worldTarget = { x: 340.5, y: -125.25 };

    const viewers: Array<{
      name: string;
      dpr: number;
      camera: AtlasCamera;
      viewport: ViewportSize;
    }> = [
      {
        name: "laptop-1x-zoomed-out",
        dpr: 1,
        camera: { x: -45, y: 30, zoom: 0.5 },
        viewport: { width: 900, height: 650 },
      },
      {
        name: "retina-2x-zoomed-in",
        dpr: 2,
        camera: { x: 210, y: -140, zoom: 1.75 },
        viewport: { width: 1440, height: 900 },
      },
      {
        name: "hidpi-3x-narrow",
        dpr: 3,
        camera: { x: 12.5, y: 88.25, zoom: 0.8 },
        viewport: { width: 640, height: 480 },
      },
    ];

    for (const viewer of viewers) {
      const cssScreen = world_to_screen_cursor(worldTarget, viewer.camera);
      const physicalPixels = { x: cssScreen.x * viewer.dpr, y: cssScreen.y * viewer.dpr };
      const normalizedCss = normalize_dpr_point(physicalPixels, viewer.dpr);
      const { cursor, viewportRect } = project_world_cursor(
        normalizedCss,
        viewer.camera,
        viewer.viewport,
      );

      expect(cursor.x).toBeCloseTo(worldTarget.x, 8);
      expect(cursor.y).toBeCloseTo(worldTarget.y, 8);

      // World viewport rect corners map back to exact local screen viewport bounds
      const topLeft = world_to_screen_cursor({ x: viewportRect.x, y: viewportRect.y }, viewer.camera);
      const bottomRight = world_to_screen_cursor(
        { x: viewportRect.x + viewportRect.width, y: viewportRect.y + viewportRect.height },
        viewer.camera,
      );
      expect(topLeft.x).toBeCloseTo(0, 8);
      expect(topLeft.y).toBeCloseTo(0, 8);
      expect(bottomRight.x).toBeCloseTo(viewer.viewport.width, 8);
      expect(bottomRight.y).toBeCloseTo(viewer.viewport.height, 8);
    }
  });

  it("throttles outbound cursor updates to 15-20 Hz and flushes the latest position", () => {
    const emitted: Array<{ x: number; y: number }> = [];
    // Even if a caller requests a faster interval (e.g. 10ms = 100 Hz), it clamps to 20 Hz (50ms)
    const throttle = create_cursor_throttle<{ x: number; y: number }>(
      (point) => emitted.push(point),
      { intervalMs: 10 },
    );
    expect(throttle.intervalMs).toBe(50);

    // Simulate 100 pointer moves over 500ms (200 Hz input)
    for (let i = 0; i < 100; i += 1) {
      throttle.push({ x: i, y: i * 2 }, i * 5);
    }

    // 500ms at 20 Hz -> 10 emissions (t = 0, 50, 100, ..., 450)
    expect(emitted.length).toBe(10);
    expect(emitted[0]).toEqual({ x: 0, y: 0 });
    expect(emitted[emitted.length - 1]).toEqual({ x: 90, y: 180 });

    // Flushing before the next 50ms boundary does not exceed 20 Hz
    expect(throttle.flush(495)).toBe(false);
    // Flushing at t = 500ms emits the latest coalesced cursor position
    expect(throttle.flush(500)).toBe(true);
    expect(emitted[emitted.length - 1]).toEqual({ x: 99, y: 198 });

    // A slower requested interval clamps to 15 Hz (67ms)
    const slowThrottle = create_cursor_throttle<number>(() => undefined, { intervalMs: 250 });
    expect(slowThrottle.intervalMs).toBe(67);
  });

  it("renders smooth live cursors with anonymous names, colors, and navigation focus indicators", async () => {
    const camera: AtlasCamera = { x: 100, y: 50, zoom: 1.5 };
    const viewport: ViewportSize = { width: 1200, height: 800 };
    const participants: TeamCursorParticipant[] = [
      {
        id: "self",
        displayName: "Local Viewer",
        cursor: { x: 0, y: 0 },
      },
      {
        id: "peer-1",
        displayName: "Amber Fox",
        color: "var(--agent-2)",
        cursor: { x: 200, y: 100 },
        viewportRect: { x: 0, y: 0, width: 400, height: 300 },
        focus: {
          view: "Atlas",
          diagram: "Knowledge Map",
          elementId: "REQ-042",
          elementLabel: "REQ-042 Live Presence",
        },
        activeView: "atlas",
      },
      {
        id: "peer-2",
        displayName: "Cobalt Owl",
        cursor: { x: 50, y: 60 },
        focus: {
          view: "Coverage",
          diagram: "Requirement Matrix",
          elementId: "COM-101",
        },
        activeView: "coverage",
      },
    ];

    await act(async () => {
      root = createRoot(container);
      root.render(
        render_team_cursors_and_focus({
          participants,
          camera,
          viewport,
          currentView: "atlas",
          localParticipantId: "self",
          focusAnchors: { "REQ-042": { x: 220, y: 120 } },
        }),
      );
    });

    const layer = container.querySelector('[data-component-id="COM-3242"]');
    expect(layer).not.toBeNull();

    // Local participant is excluded
    expect(container.querySelector('[data-testid="team-cursor-self"]')).toBeNull();

    // Peer-1 cursor is projected to screen space: (200 * 1.5 + 100, 100 * 1.5 + 50) = (400, 200)
    const peer1Cursor = container.querySelector('[data-testid="team-cursor-peer-1"]') as HTMLElement | null;
    expect(peer1Cursor).not.toBeNull();
    expect(peer1Cursor?.dataset.screenX).toBe("400");
    expect(peer1Cursor?.dataset.screenY).toBe("200");
    expect(peer1Cursor?.dataset.participantColor).toBe("var(--agent-2)");
    expect(peer1Cursor?.style.transform).toBe("translate3d(400px, 200px, 0)");

    const peer1Label = container.querySelector('[data-testid="team-cursor-label-peer-1"]');
    expect(peer1Label?.textContent).toBe("Amber Fox");

    // Peer-1 remote viewport rect is projected to screen space
    const peer1Viewport = container.querySelector('[data-testid="team-viewport-peer-1"]') as HTMLElement | null;
    expect(peer1Viewport).not.toBeNull();
    expect(peer1Viewport?.style.left).toBe("100px");
    expect(peer1Viewport?.style.top).toBe("50px");
    expect(peer1Viewport?.style.width).toBe("600px");
    expect(peer1Viewport?.style.height).toBe("450px");

    // Peer-1 focus anchor is rendered at (220 * 1.5 + 100, 120 * 1.5 + 50) = (430, 230)
    const peer1Anchor = container.querySelector('[data-testid="team-focus-anchor-peer-1"]') as HTMLElement | null;
    expect(peer1Anchor).not.toBeNull();
    expect(peer1Anchor?.style.transform).toBe("translate3d(430px, 230px, 0)");

    // Peer-2 is on a different view ("coverage"), so its canvas cursor is not drawn on "atlas",
    // while its subtle navigation/focus indicator is still visible
    expect(container.querySelector('[data-testid="team-cursor-peer-2"]')).toBeNull();

    const peer1Focus = container.querySelector('[data-testid="team-focus-peer-1"]');
    expect(peer1Focus?.textContent).toContain("Amber Fox");
    expect(peer1Focus?.textContent).toContain("REQ-042 Live Presence");

    const peer2Focus = container.querySelector('[data-testid="team-focus-peer-2"]');
    expect(peer2Focus?.textContent).toContain("Cobalt Owl");
    expect(peer2Focus?.textContent).toContain("Coverage · Requirement Matrix · COM-101");
  });
});
