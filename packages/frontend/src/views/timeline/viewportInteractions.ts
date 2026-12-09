/**
 * @implements WID-040
 *
 * Pure zoom/pan/brush math for Timeline navigation. Kept separate from the
 * DOM/pointer-event wiring (see `useTimelineLanesInteraction.ts`) so the
 * arithmetic is unit-testable without a browser, mirroring this codebase's
 * split between pure logic and hooks (e.g. `layout/useResizable.ts`).
 *
 * Every function reads/writes through the same `ScaleMapping` the rest of
 * the Timeline computational layer uses (see scaleMapping.ts), so a
 * zoom/pan/brush result is always expressed as a plain time domain the
 * caller re-renders from — these functions hold no state of their own.
 */

import type { ScaleMapping } from "./scaleMapping";

export interface Domain {
  domainStart: number;
  domainEnd: number;
}

export interface TimeRange {
  start: number;
  end: number;
}

/** Floor on the zoomed-in span, matching the axis tick generator's own
 * floor at whole seconds (axisTicks.ts) — zooming past it would show a
 * domain finer than any tick the axis can draw. */
export const MIN_SPAN_MS_DEFAULT = 1000;

export interface ZoomAtPixelOptions {
  /** Smallest allowed `domainEnd - domainStart` after zooming in. Default `MIN_SPAN_MS_DEFAULT`. */
  minSpanMs?: number;
  /** Largest allowed `domainEnd - domainStart` after zooming out. Default unbounded. */
  maxSpanMs?: number;
}

/** Zoom `scale`'s domain by `factor` (`< 1` zooms in, `> 1` zooms out),
 * keeping the time under pixel `pivotPx` fixed on screen — the standard
 * "zoom toward the cursor" behavior. A degenerate (zero-span or
 * zero-width) `scale` just holds still rather than producing NaN/Infinity. */
export function zoomAtPixel(
  scale: ScaleMapping,
  pivotPx: number,
  factor: number,
  opts: ZoomAtPixelOptions = {},
): Domain {
  const span = scale.domainEnd - scale.domainStart;
  if (span <= 0 || scale.rangeWidth <= 0 || !Number.isFinite(factor) || factor <= 0) {
    return { domainStart: scale.domainStart, domainEnd: scale.domainEnd };
  }

  const minSpanMs = opts.minSpanMs ?? MIN_SPAN_MS_DEFAULT;
  const maxSpanMs = opts.maxSpanMs ?? Infinity;
  const newSpan = Math.min(Math.max(span * factor, minSpanMs), maxSpanMs);

  const pivotTime = scale.pixelToTime(pivotPx);
  const pivotFraction = (pivotTime - scale.domainStart) / span;
  const domainStart = pivotTime - pivotFraction * newSpan;
  return { domainStart, domainEnd: domainStart + newSpan };
}

/** Shift `scale`'s domain so the content slides by `deltaPx` screen pixels
 * (positive = drag right = look further back in time). A zero-width/-span
 * `scale` holds still rather than dividing by zero. */
export function panByPixels(scale: ScaleMapping, deltaPx: number): Domain {
  const span = scale.domainEnd - scale.domainStart;
  if (span <= 0 || scale.rangeWidth <= 0) {
    return { domainStart: scale.domainStart, domainEnd: scale.domainEnd };
  }
  const pxPerMs = scale.rangeWidth / span;
  const deltaMs = deltaPx / pxPerMs;
  return { domainStart: scale.domainStart - deltaMs, domainEnd: scale.domainEnd - deltaMs };
}

/** Convert a pixel-space brush drag (endpoints in either order) into a time
 * range via `scale`, normalized so `start <= end`. */
export function brushRangeFromPixels(scale: ScaleMapping, pxA: number, pxB: number): TimeRange {
  const timeA = scale.pixelToTime(pxA);
  const timeB = scale.pixelToTime(pxB);
  return timeA <= timeB ? { start: timeA, end: timeB } : { start: timeB, end: timeA };
}

/** Domain for "fit the whole range" (double-click). Expands a degenerate or
 * empty `[fullStart, fullEnd]` around its center to `minSpanMs` so the
 * result is never zero/negative width. */
export function fitDomain(fullStart: number, fullEnd: number, minSpanMs = MIN_SPAN_MS_DEFAULT): Domain {
  if (fullEnd - fullStart >= minSpanMs) return { domainStart: fullStart, domainEnd: fullEnd };
  const center = (fullStart + fullEnd) / 2;
  return { domainStart: center - minSpanMs / 2, domainEnd: center + minSpanMs / 2 };
}
