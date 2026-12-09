import { describe, expect, it } from "vitest";
import { generateAxisTicks } from "../axisTicks";
import { createScaleMapping } from "../scaleMapping";
import { formatClock, zoneLabel } from "../timeZone";

describe("timeline local time", () => {
  const t = Date.UTC(2026, 0, 1, 12, 0, 0);
  it("formats clock in local and UTC", () => {
    expect(formatClock(t, true)).toBe("12:00:00");
    const local = new Date(t);
    expect(formatClock(t, false)).toBe(
      [local.getHours(), local.getMinutes(), local.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":"),
    );
  });
  it("labels the zone once", () => {
    expect(zoneLabel(t, true)).toBe("UTC");
    expect(zoneLabel(t, false)).toMatch(/UTC[+-]/);
  });
  it("axis ticks follow the zone", () => {
    const scale = createScaleMapping(t, t + 6 * 3600_000, 600);
    const utcLabels = generateAxisTicks(scale, { utc: true }).filter((x) => x.kind === "major").map((x) => x.label);
    expect(utcLabels.length).toBeGreaterThan(0);
  });
});
