/**
 * @implements WID-040
 *
 * Fixed 24h/7d/30d/All quick-range presets for the Timeline. These are one
 * of several ways to set the viewport (alongside zoom/pan/brush in
 * viewportInteractions.ts) rather than the only one: a preset just computes
 * a `Domain` the caller feeds into the same `onViewportChange` the other
 * gestures use, and `matchesPreset` lets the toolbar (TimelineRangeChips)
 * show a preset as active only while the live viewport still equals it —
 * any zoom, pan or brush moves the domain away from every preset and the
 * chips fall back to their inactive state on the next render, with no
 * "selected chip" state of their own to clear.
 */

import { fitDomain, type Domain } from "./viewportInteractions";

export interface RangePreset {
  key: string;
  label: string;
  /** Span in ms anchored to `fullEnd`, or `null` for "All" (fit `[fullStart, fullEnd]`). */
  spanMs: number | null;
}

const HOUR_MS = 60 * 60 * 1000;
const DAY_MS = 24 * HOUR_MS;

export const RANGE_PRESETS: readonly RangePreset[] = [
  { key: "24h", label: "24h", spanMs: DAY_MS },
  { key: "7d", label: "7d", spanMs: 7 * DAY_MS },
  { key: "30d", label: "30d", spanMs: 30 * DAY_MS },
  { key: "all", label: "All", spanMs: null },
];

/** Tolerance for treating the live viewport as "still on this preset" —
 * generous enough to absorb floating-point drift from repeated
 * zoom/pan math, tight enough that an intentional user zoom/pan/brush
 * (which moves the domain by a perceptible amount) always clears it. */
const MATCH_TOLERANCE_MS = 1000;

/** `Domain` a preset selects, anchored against `[fullStart, fullEnd]` (the
 * full data range) so "24h" always means "the last 24h of data", not wall-clock now. */
export function domainForPreset(preset: RangePreset, fullStart: number, fullEnd: number): Domain {
  if (preset.spanMs === null) return fitDomain(fullStart, fullEnd);
  return { domainStart: Math.max(fullStart, fullEnd - preset.spanMs), domainEnd: fullEnd };
}

/** Whether `domain` currently equals what `preset` would select — the basis
 * for a chip's active/inactive rendering. */
export function matchesPreset(domain: Domain, preset: RangePreset, fullStart: number, fullEnd: number): boolean {
  const target = domainForPreset(preset, fullStart, fullEnd);
  return (
    Math.abs(domain.domainStart - target.domainStart) <= MATCH_TOLERANCE_MS &&
    Math.abs(domain.domainEnd - target.domainEnd) <= MATCH_TOLERANCE_MS
  );
}
