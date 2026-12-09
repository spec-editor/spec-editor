import { describe, expect, it } from "vitest";
import { detectIdleGaps, formatIdleDuration, type TimelineIdleSpanInput } from "../idleGaps";
import { createScaleMapping } from "../scaleMapping";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

describe("formatIdleDuration", () => {
  it("formats hours and minutes together", () => {
    expect(formatIdleDuration(2 * HOUR + 15 * MINUTE)).toBe("2 h 15 min");
  });

  it("omits minutes when the duration is a whole number of hours", () => {
    expect(formatIdleDuration(3 * HOUR)).toBe("3 h");
  });

  it("omits hours when under an hour", () => {
    expect(formatIdleDuration(15 * MINUTE)).toBe("15 min");
  });

  it("rounds to the nearest minute", () => {
    expect(formatIdleDuration(90 * 1000)).toBe("2 min"); // 1.5 min rounds up
  });
});

describe("detectIdleGaps", () => {
  it("reports no seams when nothing exceeds the threshold", () => {
    const scale = createScaleMapping(0, HOUR, 600);
    const spans: TimelineIdleSpanInput[] = [
      { start: 0, end: 10 * MINUTE },
      { start: 20 * MINUTE, end: 30 * MINUTE }, // 10 min gap before, under default 30 min threshold
      { start: 55 * MINUTE, end: HOUR },
    ];

    expect(detectIdleGaps(spans, scale)).toEqual([]);
  });

  it("collapses a gap longer than the threshold into a labelled seam", () => {
    const gapStart = 10 * MINUTE;
    const gapEnd = gapStart + 2 * HOUR + 15 * MINUTE;
    const domainEnd = gapEnd + 10 * MINUTE;
    const scale = createScaleMapping(0, domainEnd, 1800); // px/ms fixed regardless of span
    const spans: TimelineIdleSpanInput[] = [
      { start: 0, end: gapStart },
      { start: gapEnd, end: domainEnd },
    ];

    const nodes = detectIdleGaps(spans, scale);

    expect(nodes).toHaveLength(1);
    const [gap] = nodes;
    expect(gap.start).toBe(gapStart);
    expect(gap.end).toBe(gapEnd);
    expect(gap.durationMs).toBe(2 * HOUR + 15 * MINUTE);
    expect(gap.label).toBe("2 h 15 min skipped");
    expect(gap.x).toBe(scale.timeToPixel(gapStart));
    expect(gap.width).toBe(scale.timeToPixel(gapEnd) - scale.timeToPixel(gapStart));
  });

  it("respects a configurable threshold", () => {
    const scale = createScaleMapping(0, HOUR, 600);
    const spans: TimelineIdleSpanInput[] = [
      { start: 0, end: 5 * MINUTE },
      { start: 15 * MINUTE, end: HOUR }, // 10 min gap
    ];

    expect(detectIdleGaps(spans, scale, { thresholdMs: 15 * MINUTE })).toEqual([]);
    const nodes = detectIdleGaps(spans, scale, { thresholdMs: 5 * MINUTE });
    expect(nodes).toHaveLength(1);
    expect(nodes[0].durationMs).toBe(10 * MINUTE);
  });

  it("does not collapse a gap exactly at the threshold — only one that exceeds it", () => {
    const scale = createScaleMapping(0, HOUR, 600);
    const spans: TimelineIdleSpanInput[] = [{ start: 0, end: 30 * MINUTE }]; // exactly 30 min gap after

    expect(detectIdleGaps(spans, scale)).toEqual([]); // default threshold is 30 min
    expect(detectIdleGaps(spans, scale, { thresholdMs: 30 * MINUTE })).toEqual([]);

    const nodes = detectIdleGaps(spans, scale, { thresholdMs: 30 * MINUTE - 1 });
    expect(nodes).toHaveLength(1);
    expect(nodes[0].durationMs).toBe(30 * MINUTE);
  });

  it("treats overlapping and touching spans as merged (no false gap)", () => {
    const scale = createScaleMapping(0, HOUR, 600);
    const spans: TimelineIdleSpanInput[] = [
      { start: 0, end: 20 * MINUTE },
      { start: 20 * MINUTE, end: 40 * MINUTE }, // touches previous end exactly
      { start: 35 * MINUTE, end: HOUR }, // overlaps previous
    ];

    expect(detectIdleGaps(spans, scale)).toEqual([]);
  });

  it("reports a leading gap before the first span and a trailing gap after the last", () => {
    const scale = createScaleMapping(0, 2 * HOUR, 1200);
    const spans: TimelineIdleSpanInput[] = [{ start: 45 * MINUTE, end: 50 * MINUTE }];

    const nodes = detectIdleGaps(spans, scale);

    expect(nodes).toHaveLength(2);
    expect(nodes[0]).toMatchObject({ start: 0, end: 45 * MINUTE });
    expect(nodes[1]).toMatchObject({ start: 50 * MINUTE, end: 2 * HOUR });
  });

  it("is deterministic across repeated calls", () => {
    const scale = createScaleMapping(0, 2 * HOUR, 1200);
    const spans: TimelineIdleSpanInput[] = [{ start: 45 * MINUTE, end: 50 * MINUTE }];

    expect(detectIdleGaps(spans, scale)).toEqual(detectIdleGaps(spans, scale));
  });

  it("returns an empty array for a degenerate domain", () => {
    const scale = createScaleMapping(1000, 1000, 100);
    expect(detectIdleGaps([], scale)).toEqual([]);
  });
});
