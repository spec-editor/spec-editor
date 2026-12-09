/**
 * @implements WID-111
 * Fixed non-UTC zone check: run with TZ=Europe/Moscow (UTC+3, no DST).
 */
import { describe, expect, it } from "vitest";
import { buildRunDetails } from "../agentsTimelineData";
import { generateAxisTicks } from "../axisTicks";
import { createScaleMapping } from "../scaleMapping";
import { formatClock, zoneLabel } from "../timeZone";

const t = Date.UTC(2026, 0, 1, 12, 0, 0);

describe("timeline local time (fixed zone)", () => {
  it("runs in a non-UTC zone", () => {
    expect(new Date(t).getTimezoneOffset()).toBe(-180);
  });
  it("axis ticks are local and switch to UTC with the toggle", () => {
    const scale = createScaleMapping(t, t + 6 * 3600_000, 600);
    const major = (utc: boolean) =>
      generateAxisTicks(scale, { utc }).filter((x) => x.kind === "major").map((x) => x.label);
    expect(major(false)[0]).toBe("15:00");
    expect(major(true)[0]).toBe("12:00");
  });
  it("zone label is shown with its offset", () => {
    expect(zoneLabel(t, false)).toMatch(/UTC\+3$/);
    expect(zoneLabel(t, true)).toBe("UTC");
  });
  it("tooltip and details timestamps are local", () => {
    expect(formatClock(t, false)).toBe("15:00:00");
    const d = buildRunDetails([{ ts: new Date(t).toISOString(), kind: "run/start", payload: { label: "go" } }]);
    expect(d.log[0]).toBe("15:00:00 run/start — go");
  });
  it("copyable ISO timestamps are UTC", () => {
    expect(new Date(t).toISOString()).toBe("2026-01-01T12:00:00.000Z");
  });
});
