import { describe, expect, it } from "vitest";
import { generateAxisTicks } from "../axisTicks";
import { createScaleMapping } from "../scaleMapping";

describe("generateAxisTicks", () => {
  it("returns an empty array for a degenerate scale", () => {
    expect(generateAxisTicks(createScaleMapping(0, 0, 1000))).toEqual([]);
    expect(generateAxisTicks(createScaleMapping(0, 1000, 0))).toEqual([]);
  });

  it("uses year ticks when zoomed out over decades", () => {
    const start = Date.UTC(2000, 0, 1);
    const end = Date.UTC(2030, 0, 1);
    const scale = createScaleMapping(start, end, 900); // very sparse
    const ticks = generateAxisTicks(scale);
    const majors = ticks.filter((t) => t.kind === "major");
    expect(majors.length).toBeGreaterThan(0);
    for (const t of majors) {
      expect(t.label).toMatch(/^\d{4}$/);
    }
  });

  it("uses month labels at month density", () => {
    const start = Date.UTC(2024, 0, 1);
    const end = Date.UTC(2024, 11, 31);
    // Wide enough that a handful of months fit with >=80px spacing each.
    const scale = createScaleMapping(start, end, 1400);
    const ticks = generateAxisTicks(scale);
    const majors = ticks.filter((t) => t.kind === "major");
    expect(majors.length).toBeGreaterThan(1);
    for (const t of majors) {
      expect(t.label).toMatch(/^[A-Z][a-z]{2} \d{4}$/);
    }
  });

  it("uses HH:mm:ss labels and floors at whole seconds when zoomed in tight", () => {
    const start = Date.UTC(2024, 0, 1, 0, 0, 0);
    const end = Date.UTC(2024, 0, 1, 0, 0, 10); // 10s span
    const scale = createScaleMapping(start, end, 4000); // extremely dense
    const ticks = generateAxisTicks(scale);
    const majors = ticks.filter((t) => t.kind === "major");
    expect(majors.length).toBeGreaterThan(0);
    for (const t of majors) {
      expect(t.label).toMatch(/^\d{2}:\d{2}:\d{2}$/);
      expect(t.time % 1000).toBe(0); // no sub-second ticks
    }
  });

  it("keeps major labels at least minMajorSpacingPx apart", () => {
    const scale = createScaleMapping(0, 3_600_000, 1000); // 1 hour over 1000px
    const ticks = generateAxisTicks(scale, { minMajorSpacingPx: 80 });
    const majors = ticks.filter((t) => t.kind === "major");
    for (let i = 1; i < majors.length; i++) {
      expect(majors[i].x - majors[i - 1].x).toBeGreaterThanOrEqual(80 - 1e-9);
    }
  });

  it("includes minor ticks between major ticks when they don't overcrowd", () => {
    const scale = createScaleMapping(0, 60 * 60_000, 1200); // 1 hour, plenty of room
    const ticks = generateAxisTicks(scale);
    expect(ticks.some((t) => t.kind === "minor")).toBe(true);
    for (const t of ticks.filter((t) => t.kind === "minor")) {
      expect(t.label).toBe("");
    }
  });

  it("omits minor ticks entirely when even the minor step would overcrowd", () => {
    // pxPerMs chosen so the 30s major step just clears an 80px major
    // threshold (30000 * pxPerMs === 80), leaving the 15s minor step at
    // 40px — under a 50px minor threshold, so minors are dropped.
    const span = 1_000_000;
    const scale = createScaleMapping(0, span, 2667);
    const ticks = generateAxisTicks(scale, { minMajorSpacingPx: 80, minMinorSpacingPx: 50 });
    expect(ticks.some((t) => t.kind === "major")).toBe(true);
    expect(ticks.every((t) => t.kind === "major")).toBe(true);
  });

  it("produces ticks in ascending time order", () => {
    const scale = createScaleMapping(0, 24 * 60 * 60_000, 2000);
    const ticks = generateAxisTicks(scale);
    for (let i = 1; i < ticks.length; i++) {
      expect(ticks[i].time).toBeGreaterThan(ticks[i - 1].time);
    }
  });

  it("is deterministic across repeated calls at the same scale", () => {
    const scale = createScaleMapping(0, 5_000_000, 800);
    expect(generateAxisTicks(scale)).toEqual(generateAxisTicks(scale));
  });
});
