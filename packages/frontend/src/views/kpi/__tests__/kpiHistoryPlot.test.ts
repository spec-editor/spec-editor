import { describe, expect, it } from "vitest";
import { plotPoints, kpiStatus, currentValue, fetchKpiValues } from "../kpiModel";

/** @implements COM-1160 */
describe("MOD-007.plot_kpi_history", () => {
  const history = Array.from({ length: 30 }, (_, i) => ({
    day: new Date(Date.UTC(2026, 8, 1 + i)).toISOString().slice(0, 10),
    value: i,
  })).reverse();

  it("has one point per day in time order for a 30-day daily history", () => {
    const pts = plotPoints([...history, { day: "2026-09-01", value: 99 }]);
    expect(pts).toHaveLength(30);
    expect(pts.map((p) => p.day)).toEqual(
      Array.from({ length: 30 }, (_, i) => new Date(Date.UTC(2026, 8, 1 + i)).toISOString().slice(0, 10)),
    );
    expect(pts[0].value).toBe(99);
  });

  it("marks a KPI beyond tolerance as deviating", () => {
    const rec = { value: 12, deviation: true, target: 8, direction: "min" as const, tolerance: 10, history: [] };
    expect(kpiStatus(rec)).toBe("deviating");
    expect(kpiStatus({ ...rec, value: 8.5, deviation: false })).toBe("ok");
  });

  it("uses the materialized current value even with repeated history days", () => {
    const rec = { value: 3, deviation: true, target: 2, direction: "min" as const, history: [
      { day: "2026-09-01", value: 0 }, { day: "2026-09-01", value: 1 },
    ] };
    expect(currentValue(rec)).toBe(3);
    expect(kpiStatus({ ...rec, value: null, deviation: null })).toBe("no-data");
  });

  it("reads the same tool and record shape that the Ops tick writes", async () => {
    const values = { "KPI-1": { value: 3, target: 2, deviation: true, direction: "min", history: [{ day: "2026-09-01", value: 3 }] } };
    const mcp = { callToolJson: async (name: string, args: object) => {
      expect(name).toBe("kpi_values");
      expect(args).toEqual({});
      return { kpi_values: values };
    } };
    expect(await fetchKpiValues(mcp as never)).toEqual(values);
  });
});
