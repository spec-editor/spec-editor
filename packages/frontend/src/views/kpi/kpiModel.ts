/**
 * views/kpi/kpiModel.ts — reads the `kpi_values` projection and derives what
 * the KPI card, the KPI list and the Run × Dynamic history plot draw.
 *
 * The `kpi_values` tool returns the Ops tick's current values and daily history.
 *
 * @implements COM-1159
 * @implements COM-1160
 * @implements WID-160
 */
import type { ElementListClient } from "@/mcp/elementList";

export interface KpiPoint {
  day: string;
  value: number;
}

export interface KpiRecord {
  value: number | null;
  computed_at?: string;
  error?: string;
  deviation: boolean | null;
  target: number | null;
  /** Trailing baseline used when a maximise/minimise KPI has no typed target. */
  trailing_baseline?: number | null;
  direction: "min" | "max" | "range";
  /** percent of the target */
  tolerance?: number;
  unit?: string;
  /** The role whose zone the KPI measures (the kpi element's `owner_role`). */
  owner_role?: string;
  trend?: "up" | "down" | "flat" | number;
  /** An experiment variant assigned to the role; `since` is the UTC day it began. */
  variant?: { id: string; since: string };
  history: KpiPoint[];
}

export type KpiValues = Record<string, KpiRecord>;
export type KpiStatus = "ok" | "deviating" | "no-data";

export async function fetchKpiValues(mcp: ElementListClient): Promise<KpiValues> {
  const r = await (mcp as unknown as { callToolJson<T>(n: string, a: object): Promise<T> }).callToolJson<{
    kpi_values: KpiValues;
    error?: string;
  }>("kpi_values", {});
  if (r.error) throw new Error(r.error);
  return r.kpi_values;
}

export function currentValue(rec: KpiRecord): number | null {
  return typeof rec.value === "number" && Number.isFinite(rec.value) ? rec.value : null;
}

/** A KPI within tolerance of its target is ok; `min` means lower is better. */
export function kpiStatus(rec: KpiRecord): KpiStatus {
  const v = currentValue(rec);
  if (v === null) return "no-data";
  return rec.deviation ? "deviating" : "ok";
}

/** Plot data of a KPI's history: one point per day (the day's last value), in time order. */
export function plotPoints(history: KpiPoint[]): KpiPoint[] {
  const perDay = new Map<string, KpiPoint>();
  for (const p of [...history].sort((a, b) => a.day.localeCompare(b.day))) {
    perDay.set(p.day, p);
  }
  return [...perDay.values()];
}

/** The KPIs of one role's zone, by KPI id. */
export function kpisOfRole(values: KpiValues, role: string): [string, KpiRecord][] {
  return Object.entries(values)
    .filter(([, rec]) => rec.owner_role === role)
    .sort(([a], [b]) => a.localeCompare(b));
}

/** Direction of the trend: the stored one, else the last two history days. */
export function trendOf(rec: KpiRecord): "up" | "down" | "flat" | null {
  if (rec.trend === "up" || rec.trend === "down" || rec.trend === "flat") return rec.trend;
  if (typeof rec.trend === "number") return rec.trend > 0 ? "up" : rec.trend < 0 ? "down" : "flat";
  const pts = plotPoints(rec.history);
  if (pts.length < 2) return null;
  const d = pts[pts.length - 1].value - pts[pts.length - 2].value;
  return d > 0 ? "up" : d < 0 ? "down" : "flat";
}

/** Change of the KPI after its role's variant began: current value minus the last one before `since`. */
export function variantChange(rec: KpiRecord): { id: string; before: number; after: number } | null {
  const v = currentValue(rec);
  if (!rec.variant || v === null) return null;
  const before = plotPoints(rec.history).filter((p) => p.day < rec.variant!.since).pop();
  return before ? { id: rec.variant.id, before: before.value, after: v } : null;
}
