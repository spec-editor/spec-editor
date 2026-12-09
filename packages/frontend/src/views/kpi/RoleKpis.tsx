"use client";

/**
 * views/kpi/RoleKpis.tsx — the KPIs of one role in its Agents timeline lane
 * header (SCR-010): current value, target, trend, a link to the KPI's history
 * plot, an explicit empty state, and the KPI change after an experiment variant.
 *
 * @implements WID-160
 */
import { currentValue, kpisOfRole, kpiStatus, trendOf, variantChange, type KpiValues } from "./kpiModel";

const STATUS_COLOR = { ok: "var(--log-info)", deviating: "var(--log-error)", "no-data": "var(--log-trace)" };
const TREND_MARK = { up: "↑", down: "↓", flat: "→" };

const boxStyle = {
  fontSize: "0.65em",
  background: "var(--bg)",
  color: "var(--text)",
  whiteSpace: "nowrap",
  overflow: "hidden",
  textOverflow: "ellipsis",
} as const;

export function RoleKpis({ role, values }: { role: string; values: KpiValues | null }) {
  if (!values) return null;
  const kpis = kpisOfRole(values, role).filter(([, rec]) => currentValue(rec) !== null);
  if (kpis.length === 0) {
    return (
      <span data-spec-id="WID-160" data-testid="role-kpis-empty" data-role={role} style={boxStyle}>
        no KPI value
      </span>
    );
  }
  return (
    <span data-spec-id="WID-160" data-testid="role-kpis" data-role={role} style={boxStyle}>
      {kpis.map(([id, rec]) => {
        const trend = trendOf(rec);
        const change = variantChange(rec);
        return (
          <span key={id} data-testid="role-kpi" data-kpi-id={id} data-status={kpiStatus(rec)} style={{ marginRight: 8 }}>
            <a
              href={`?element=${encodeURIComponent(id)}&time=run&media=dynamic`}
              data-testid="role-kpi-link"
              style={{ pointerEvents: "auto", color: STATUS_COLOR[kpiStatus(rec)] }}
            >
              {id}
            </a>{" "}
            <span data-testid="role-kpi-value">{currentValue(rec)}</span>
            {" / "}
            <span data-testid="role-kpi-target">{rec.target}</span>
            {rec.unit ? ` ${rec.unit}` : ""}{" "}
            <span data-testid="role-kpi-trend" data-trend={trend ?? "none"}>
              {trend ? TREND_MARK[trend] : "·"}
            </span>
            {change && (
              <span data-testid="role-kpi-variant" data-variant-id={change.id}>
                {" "}
                {change.id}: {change.before} → {change.after}
              </span>
            )}
          </span>
        );
      })}
    </span>
  );
}
