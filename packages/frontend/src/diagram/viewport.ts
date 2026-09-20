/**
 * Pure pan/zoom math for the diagram viewport (task 9.3 — ported from
 * `packages/vscode-extension/src/bridge.js`'s `panX/panY/scale` +
 * `applyTransform`/`fitWidth`, minus the DOM/globals: everything here is a
 * plain function over a `Transform`, applied to a wrapper `<div>` that
 * `MermaidDiagram` owns (never `svg.style.transform` — see that
 * component's comment for why: the VS Code webview's own bridge.js may
 * still be attached and manipulates the `<svg>` directly).
 */

export interface Transform {
  scale: number;
  x: number;
  y: number;
}

export interface Size {
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

export const MIN_SCALE = 0.2;
export const MAX_SCALE = 6;

/** Clamp a scale factor to [MIN_SCALE, MAX_SCALE]; non-finite input → 1. */
export function clampScale(scale: number): number {
  if (!Number.isFinite(scale)) return 1;
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, scale));
}

/**
 * Zoom so the given `point` (in the viewport's local/container
 * coordinates — e.g. cursor position relative to the container's
 * top-left) stays visually fixed while the scale changes to `nextScale`
 * (clamped).
 */
export function zoomAtPoint(
  current: Transform,
  point: Point,
  nextScale: number,
): Transform {
  const scale = clampScale(nextScale);
  // Point in content-space before the zoom.
  const contentX = (point.x - current.x) / current.scale;
  const contentY = (point.y - current.y) / current.scale;
  return {
    scale,
    x: point.x - contentX * scale,
    y: point.y - contentY * scale,
  };
}

/**
 * Wheel zoom about `point`. Mirrors bridge.js's own sign convention:
 * positive `deltaY` (scroll down/away) zooms OUT, negative zooms IN.
 */
export function zoomByWheel(
  current: Transform,
  point: Point,
  deltaY: number,
  sensitivity = 0.01,
): Transform {
  return zoomAtPoint(current, point, current.scale - deltaY * sensitivity);
}

/** Multiply the scale by `factor` (for +/− buttons and keyboard), about `point`. */
export function zoomByFactor(
  current: Transform,
  point: Point,
  factor: number,
): Transform {
  return zoomAtPoint(current, point, current.scale * factor);
}

/** Pure translation — scale unchanged. */
export function panBy(current: Transform, dx: number, dy: number): Transform {
  return { scale: current.scale, x: current.x + dx, y: current.y + dy };
}

/**
 * Fit `content` inside `container` (minus `padding` on each side), capped
 * at `maxScale`, and centered. Degenerate content (zero width/height)
 * returns the identity transform rather than dividing by zero.
 */
export function fitTransform(
  container: Size,
  content: Size,
  maxScale: number = MAX_SCALE,
  padding = 0,
): Transform {
  if (!content.width || !content.height) {
    return { scale: 1, x: 0, y: 0 };
  }
  const availW = Math.max(0, container.width - padding * 2);
  const availH = Math.max(0, container.height - padding * 2);
  const rawScale = Math.min(
    availW / content.width,
    availH / content.height,
    maxScale,
  );
  const scale = clampScale(rawScale);
  const x = (container.width - content.width * scale) / 2;
  const y = (container.height - content.height * scale) / 2;
  return { scale, x, y };
}

/** Format a `Transform` as a CSS `transform` value. */
export function toCssTransform(t: Transform): string {
  return `translate(${t.x}px, ${t.y}px) scale(${t.scale})`;
}
