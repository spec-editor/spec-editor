/**
 * @implements WID-039
 *
 * Detects idle gaps in the Timeline's visible domain — stretches with no
 * events/durations at all, longer than a configurable threshold — and
 * collapses each into a "seam" annotated with how much time it skipped
 * (e.g. "2 h 15 min skipped"). Reads/writes position purely through the
 * shared `ScaleMapping` (see scaleMapping.ts), like the rest of the Timeline
 * computational layer, so seams always line up with the current zoom/pan.
 *
 * Pure in `(spans, scale, opts)`: no state carried across calls, spans are
 * always merged in a fixed `(start, end)` order, so the same viewport and
 * data always yield the same seams.
 */

import type { ScaleMapping } from "./scaleMapping";
import { uiText } from "@/config/uiPresentation";

/** One occupied interval on the Timeline — a deploy/incident/agent-run span,
 * or an instantaneous event (`start === end`). */
export interface TimelineIdleSpanInput {
  start: number;
  end: number;
}

export interface TimelineIdleGapNode {
  /** Start of the idle stretch, ms epoch. */
  start: number;
  /** End of the idle stretch, ms epoch. */
  end: number;
  /** `end - start`, in ms. */
  durationMs: number;
  /** Left edge of the seam's screen box, in pixels. */
  x: number;
  /** Width of the seam's screen box, in pixels. */
  width: number;
  /** e.g. "2 h 15 min skipped". */
  label: string;
}

export interface DetectIdleGapsOptions {
  /** Minimum idle duration, in ms, that collapses into a seam. Configurable
   * via the widget's idle-threshold setting; default 30 minutes. */
  thresholdMs?: number;
}

const MINUTE_MS = 60_000;

/** Default idle-gap threshold (30 minutes), used when the widget config
 * doesn't override it. */
export const IDLE_GAP_THRESHOLD_MS_DEFAULT = 30 * MINUTE_MS;

/** Formats a duration as e.g. "2 h 15 min", "2 h" or "15 min", rounding to
 * the nearest minute. */
export function formatIdleDuration(durationMs: number): string {
  const totalMinutes = Math.round(durationMs / MINUTE_MS);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  const parts: string[] = [];
  if (hours > 0) parts.push(uiText("idleHours", { n: hours }));
  if (minutes > 0 || hours === 0) parts.push(uiText("idleMinutes", { n: minutes }));
  return parts.join(" ");
}

const SEAM_LABEL_CHAR_PX = 7;
const SEAM_LABEL_PAD_PX = 6;

/** Decides which seam labels are drawn: left to right, a label whose centred
 * box would overlap the previously drawn one is elided (the seam keeps its
 * hatch and tooltip). Returns the indices of gaps whose label is shown. */
export function visibleSeamLabelIndices(gaps: readonly TimelineIdleGapNode[]): Set<number> {
  const shown = new Set<number>();
  let lastRight = -Infinity;
  gaps.forEach((gap, i) => {
    const half = (gap.label.length * SEAM_LABEL_CHAR_PX) / 2;
    const center = gap.x + Math.max(gap.width, 1) / 2;
    if (center - half - SEAM_LABEL_PAD_PX < lastRight) return;
    shown.add(i);
    lastRight = center + half;
  });
  return shown;
}

/** Finds stretches of `scale`'s visible domain covered by none of `spans`
 * and strictly longer than `thresholdMs`, and returns them as seams with a
 * "skipped" duration label. A gap exactly at the threshold does not
 * collapse — only one that exceeds it does. Overlapping/touching spans are
 * merged before gaps are measured; spans are clipped to the domain. */
export function detectIdleGaps(
  spans: readonly TimelineIdleSpanInput[],
  scale: ScaleMapping,
  opts: DetectIdleGapsOptions = {},
): TimelineIdleGapNode[] {
  const thresholdMs = opts.thresholdMs ?? IDLE_GAP_THRESHOLD_MS_DEFAULT;
  const { domainStart, domainEnd } = scale;
  if (domainEnd <= domainStart) return [];

  const ordered = [...spans]
    .map((s) => (s.start <= s.end ? s : { start: s.end, end: s.start }))
    .sort((a, b) => a.start - b.start || a.end - b.end);

  const covered: Array<{ start: number; end: number }> = [];
  for (const span of ordered) {
    const start = Math.max(span.start, domainStart);
    const end = Math.min(span.end, domainEnd);
    if (end < start) continue;
    const last = covered[covered.length - 1];
    if (last && start <= last.end) {
      last.end = Math.max(last.end, end);
    } else {
      covered.push({ start, end });
    }
  }

  const gaps: Array<{ start: number; end: number }> = [];
  let cursor = domainStart;
  for (const span of covered) {
    if (span.start > cursor) gaps.push({ start: cursor, end: span.start });
    cursor = Math.max(cursor, span.end);
  }
  if (cursor < domainEnd) gaps.push({ start: cursor, end: domainEnd });

  return gaps
    .filter((gap) => gap.end - gap.start > thresholdMs)
    .map((gap) => {
      const durationMs = gap.end - gap.start;
      const x = scale.timeToPixel(gap.start);
      const width = scale.timeToPixel(gap.end) - x;
      return {
        start: gap.start,
        end: gap.end,
        durationMs,
        x,
        width,
        label: uiText("idleSkipped", { duration: formatIdleDuration(durationMs) }),
      };
    });
}
