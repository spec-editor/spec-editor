"use client";

/**
 * views/kpi/KpiViews.tsx — the KPI list of the metrics aspect dashboard, the
 * KPI element card block and the Run × Dynamic plot of a KPI's history; all
 * read `kpi_values`.
 *
 * @implements COM-1159
 * @implements COM-1160
 * @implements COM-2414
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { currentValue, fetchKpiValues, kpiStatus, plotPoints, type KpiRecord, type KpiValues } from "./kpiModel";

const STATUS_COLOR = { ok: "var(--log-info)", deviating: "var(--log-error)", "no-data": "var(--log-trace)" };

export function useKpiValues(): KpiValues | null {
  const mcp = useMcp();
  const [values, setValues] = useState<KpiValues | null>(null);
  useEffect(() => {
    let live = true;
    const refresh = () => fetchKpiValues(mcp)
      .then((v) => live && setValues(v))
      .catch(() => live && setValues({}));
    void refresh();
    const timer = setInterval(refresh, 15_000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [mcp]);
  return values;
}

export function Sparkline({ rec }: { rec: KpiRecord }) {
  const pts = plotPoints(rec.history);
  if (pts.length < 2) return null;
  const vs = pts.map((p) => p.value);
  const lo = Math.min(...vs);
  const span = Math.max(...vs) - lo || 1;
  const d = pts.map((p, i) => `${(i / (pts.length - 1)) * 100},${28 - ((p.value - lo) / span) * 26}`).join(" ");
  return (
    <svg viewBox="0 0 100 30" width={100} height={30} data-testid="kpi-sparkline" aria-hidden="true">
      <polyline points={d} fill="none" stroke="currentColor" strokeWidth={1.5} />
    </svg>
  );
}

function valueLine(rec: KpiRecord): string {
  const v = currentValue(rec);
  const unit = rec.unit ? ` ${rec.unit}` : "";
  const ref =
    typeof rec.target === "number"
      ? `${rec.target}${unit}`
      : typeof rec.trailing_baseline === "number"
        ? `baseline ${rec.trailing_baseline}${unit}`
        : null;
  // @implements COM-1744 — a KPI with no samples shows «no data yet», never 0; targetless KPIs show trailing baseline.
  if (v === null) return ref ? `no data yet / ${ref}` : "no data yet";
  return ref ? `${v} / ${ref}` : `${v}${unit}`;
}

/** KPI list of the metrics aspect dashboard. */
export function KpiList({ onSelect }: { onSelect?: (id: string) => void }) {
  const values = useKpiValues();
  if (!values) return null;
  const ids = Object.keys(values).sort();
  return (
    <div data-spec-id="WID-153" data-testid="kpi-list">
      {ids.length === 0 ? (
        <p data-testid="kpi-list-empty">No KPI values yet.</p>
      ) : (
        <ul>
          {ids.map((id) => {
            const status = kpiStatus(values[id]);
            return (
              <li key={id} data-testid="kpi-list-row" data-kpi-id={id} data-status={status}>
                <button type="button" className="element-id-chip" onClick={() => onSelect?.(id)}>
                  {id}
                </button>{" "}
                <span data-testid="kpi-list-value" style={{ color: STATUS_COLOR[status] }}>
                  {valueLine(values[id])}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** KPI block of the element card: value against target and the history sparkline. */
export function KpiCardBlock({ elementId }: { elementId: string }) {
  const rec = useKpiValues()?.[elementId];
  if (!rec) return null;
  const status = kpiStatus(rec);
  return (
    <section data-spec-id="WID-153" data-testid="kpi-card" data-status={status}>
      <h4>KPI</h4>
      <p data-testid="kpi-card-value" style={{ color: STATUS_COLOR[status] }}>
        {valueLine(rec)} ({rec.direction})
      </p>
      <Sparkline rec={rec} />
    </section>
  );
}

/** Run × Dynamic plot of a KPI's history: one point per day. */
export function KpiHistoryPlot({ elementId }: { elementId: string }) {
  const rec = useKpiValues()?.[elementId];
  if (!rec) return null;
  const pts = plotPoints(rec.history);
  const vs = pts.map((p) => p.value);
  const ref = typeof rec.target === "number" ? rec.target : typeof rec.trailing_baseline === "number" ? rec.trailing_baseline : null;
  const bounds = ref !== null ? [...vs, ref] : vs.length > 0 ? vs : [0];
  const lo = Math.min(...bounds);
  const span = Math.max(...bounds) - lo || 1;
  const y = (v: number) => 110 - ((v - lo) / span) * 100;
  return (
    <svg viewBox="0 0 300 120" width="100%" height={160} data-spec-id="CON-197" data-testid="kpi-history-plot">
      {ref !== null && (
        <line x1={0} x2={300} y1={y(ref)} y2={y(ref)} stroke="currentColor" strokeDasharray="4 3" />
      )}
      {pts.map((p, i) => (
        <circle key={p.day} data-testid="kpi-history-point" data-at={p.day} cx={pts.length > 1 ? (i / (pts.length - 1)) * 290 + 5 : 150} cy={y(p.value)} r={3} />
      ))}
    </svg>
  );
}

/**
 * Stalls per day and time to recovery of the policy layer's remedies, shown
 * without a target: the values come from the journaled `policy/remedy-outcome`.
 *
 * @implements COM-2414
 */
export function StallKpis() {
  const mcp = useMcp();
  const [values, setValues] = useState<KpiValues | null>(null);
  const load = useCallback(() => fetchKpiValues(mcp).then(setValues).catch(() => setValues({})), [mcp]);
  useEffect(() => {
    void load();
  }, [load]);
  const line = (id: string) => {
    const rec = values?.[id];
    const v = rec ? currentValue(rec) : null;
    return v === null ? "—" : `${v}${rec?.unit ? ` ${rec.unit}` : ""}`;
  };
  return (
    <div className="stall-kpis-inline" data-testid="stall-kpis">
      <ul className="duty-kpi-list">
        <li data-testid="stall-kpi" data-kpi-id="stalls_per_day">
          Stalls per day: <span data-testid="stall-kpi-value">{line("stalls_per_day")}</span>
        </li>
        <li data-testid="stall-kpi" data-kpi-id="time_to_recovery">
          Time to recovery: <span data-testid="stall-kpi-value">{line("time_to_recovery")}</span>
        </li>
      </ul>
      <button type="button" className="toolbar-btn" data-testid="stall-kpis-refresh" onClick={() => void load()}>
        Refresh
      </button>
    </div>
  );
}

/**
 * Ops tick block of the operator-on-duty role: `auto_answer_agreement` per
 * class (`auto_answer_agreement.<class>`) and `auto_answers_per_day`.
 *
 * @implements COM-1569
 */
export function OperatorDutyKpis() {
  const values = useKpiValues();
  const ids = Object.keys(values ?? {}).filter(
    (id) => id === "auto_answers_per_day" || id.startsWith("auto_answer_agreement"),
  );
  if (!values || ids.length === 0) return null;
  return (
    <ul className="duty-kpi-list" data-spec-id="CON-198" data-testid="operator-duty-kpis">
      {ids.map((id) => (
        <li key={id} data-testid="operator-duty-kpi" data-kpi-id={id} data-status={kpiStatus(values[id])}>
          {id}: <span data-testid="operator-duty-kpi-value">{valueLine(values[id])}</span>
        </li>
      ))}
    </ul>
  );
}
