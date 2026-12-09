/**
 * Linear time↔pixel mapping shared by the Timeline computational layer
 * (SCR-010 widgets). Any widget that needs to place an element on the
 * screen — label clustering (WID-039), axis navigation (WID-040), lane
 * layout (WID-038) — converts through the same `ScaleMapping` so a given
 * zoom/pan state produces one consistent geometry across all of them.
 */

export interface ScaleMapping {
  /** Start of the visible time domain, ms epoch. */
  readonly domainStart: number;
  /** End of the visible time domain, ms epoch. */
  readonly domainEnd: number;
  /** Pixel width of the visible range. */
  readonly rangeWidth: number;
  /** Domain time (ms epoch) → pixel offset within the range. */
  timeToPixel(timeMs: number): number;
  /** Pixel offset within the range → domain time (ms epoch). Inverse of `timeToPixel`. */
  pixelToTime(px: number): number;
}

/** Linear `ScaleMapping` over `[domainStart, domainEnd]` → `[0, rangeWidth]`.
 * A degenerate domain (`domainEnd <= domainStart`) maps every time to pixel 0
 * rather than dividing by zero. */
export function createScaleMapping(
  domainStart: number,
  domainEnd: number,
  rangeWidth: number,
): ScaleMapping {
  const span = domainEnd - domainStart;
  const pxPerMs = span > 0 ? rangeWidth / span : 0;

  return {
    domainStart,
    domainEnd,
    rangeWidth,
    timeToPixel(timeMs: number): number {
      return pxPerMs === 0 ? 0 : (timeMs - domainStart) * pxPerMs;
    },
    pixelToTime(px: number): number {
      return pxPerMs === 0 ? domainStart : domainStart + px / pxPerMs;
    },
  };
}
