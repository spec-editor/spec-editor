/**
 * @implements WID-111
 * Runs under a fixed non-UTC zone (Europe/Moscow, UTC+3, no DST).
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { generateAxisTicks } from "../axisTicks";
import { createScaleMapping } from "../scaleMapping";
import { formatClock, zoneLabel } from "../timeZone";

const prevTz = process.env.TZ;
beforeAll(() => {
  process.env.TZ = "Europe/Moscow";
});
afterAll(() => {
  if (prevTz === undefined) delete process.env.TZ;
  else process.env.TZ = prevTz;
});

describe("timeline local time under Europe/Moscow", () => {
  const t = Date.UTC(2026, 0, 1, 12, 0, 0);
  it("shifts clock by +3h locally, UTC unchanged", () => {
    expect(formatClock(t, false)).toBe("15:00:00");
    expect(formatClock(t, true)).toBe("12:00:00");
  });
  it("labels the zone with its offset", () => {
    expect(zoneLabel(t, false)).toMatch(/UTC\+3$/);
  });
  it("axis ticks are local, ISO stays UTC", () => {
    const scale = createScaleMapping(t, t + 6 * 3600_000, 600);
    const labels = generateAxisTicks(scale).filter((x) => x.kind === "major").map((x) => x.label);
    expect(labels[0]).toBe("15:00");
    expect(new Date(t).toISOString()).toBe("2026-01-01T12:00:00.000Z");
  });
});
