"use client";

/**
 * views/board/DeliveryBurndown.tsx — the «Burndown» tab of the Design × Dynamic
 * Delivery view: a 14-day classic release burndown chart and project Convergence
 * KPI computed from the journal via `delivery_board`.
 *
 * @implements WID-165
 * @implements WID-165.render_delivery_burndown
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { ErrorBanner, LoadingState } from "@/components/ui";

export type BurndownUnit = "sources" | "elements";

export interface BurndownDayPoint {
  /** ISO calendar day YYYY-MM-DD. */
  date: string;
  received: number;
  closed: number;
  confirmed?: number;
  deprecated?: number;
  /** Daily convergence = closed - received. */
  convergence: number;
  /** Remaining open approved non-backlog scope at end of day. */
  remaining_scope: number;
}

export interface BurndownProjectionPoint {
  date: string;
  remaining_scope: number;
}

export type TrendDirection = "improving" | "worsening" | "stable";
export type ConvergenceState = "converging" | "diverging" | "flat";

export interface BurndownTrend {
  window_days: number;
  short_window_days: number;
  avg_3d: number;
  avg_7d: number;
  delta: number;
  direction: TrendDirection;
}

export interface BurndownProjection {
  avg_convergence: number;
  converging: boolean;
  days_to_zero: number | null;
  projected_zero_date: string | null;
  points: BurndownProjectionPoint[];
}

export interface BurndownUnitReport {
  unit: BurndownUnit;
  days: number;
  as_of?: string;
  open_scope: number;
  today?: BurndownDayPoint;
  avg_convergence: number;
  trend: BurndownTrend;
  projection: BurndownProjection;
  series: BurndownDayPoint[];
}

export interface ConvergenceBurndownPayload {
  sources?: BurndownUnitReport;
  elements?: BurndownUnitReport;
}

interface BurndownBoardPayload {
  available?: boolean;
  reason?: string;
  convergence_burndown?: ConvergenceBurndownPayload | null;
}

export interface NormalizedBurndownPoint {
  date: string;
  received: number;
  closed: number;
  confirmed?: number;
  deprecated?: number;
  convergence: number;
  remaining_scope: number;
}

export interface BurndownViewModel {
  unit: BurndownUnit;
  points: NormalizedBurndownPoint[];
  openScope: number;
  convergenceToday: number;
  closedToday: number;
  receivedToday: number;
  avgConvergence: number;
  avg3d: number;
  trendWindowDays: number;
  shortWindowDays: number;
  convergenceState: ConvergenceState;
  trendDirection: TrendDirection;
  trendDelta: number;
  projectedDaysToZero: number | null;
  projectedZeroDate: string | null;
  projection: BurndownProjectionPoint[];
}

const DEFAULT_DAYS = 14;
const MAX_PROJECTION_DAYS = 7;

function shortDateLabel(isoDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate);
  if (!match) return isoDate;
  return `${match[3]}.${match[2]}`;
}

function formatSigned(value: number): string {
  const rounded = Number.isInteger(value) ? String(value) : value.toFixed(1);
  return value > 0 ? `+${rounded}` : rounded;
}

function isUnitReport(value: unknown): value is BurndownUnitReport {
  return Boolean(
    value &&
      typeof value === "object" &&
      Array.isArray((value as BurndownUnitReport).series),
  );
}

/**
 * Selects the active unit's burndown report from a `delivery_board` payload.
 *
 * @implements WID-165
 * @implements WID-165.render_delivery_burndown
 */
export function selectBurndownSeries(
  payload: BurndownBoardPayload | null | undefined,
  unit: BurndownUnit,
): BurndownUnitReport | null {
  const raw = payload?.convergence_burndown;
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw[unit];
  return isUnitReport(candidate) ? candidate : null;
}

/**
 * Builds the normalized 14-day release burndown and Convergence KPI model for a unit.
 *
 * @implements WID-165
 * @implements WID-165.render_delivery_burndown
 */
export function buildBurndownViewModel(
  report: BurndownUnitReport,
  unit: BurndownUnit,
  maxDays = DEFAULT_DAYS,
): BurndownViewModel {
  const points: NormalizedBurndownPoint[] = report.series.slice(-maxDays).map((p) => {
    const received = Number(p.received) || 0;
    const closed = Number(p.closed) || 0;
    const convergence = typeof p.convergence === "number" ? p.convergence : closed - received;
    const remaining_scope = Math.max(0, Number(p.remaining_scope) || 0);
    return {
      date: p.date,
      received,
      closed,
      confirmed: p.confirmed,
      deprecated: p.deprecated,
      convergence,
      remaining_scope,
    };
  });

  const last = points[points.length - 1];
  const today = report.today;
  const openScope = typeof report.open_scope === "number" ? report.open_scope : (last?.remaining_scope ?? 0);
  const closedToday = typeof today?.closed === "number" ? today.closed : (last?.closed ?? 0);
  const receivedToday = typeof today?.received === "number" ? today.received : (last?.received ?? 0);
  const convergenceToday =
    typeof today?.convergence === "number"
      ? today.convergence
      : (last ? last.convergence : closedToday - receivedToday);

  const trendWindowDays = report.trend.window_days;
  const shortWindowDays = report.trend.short_window_days;
  const avgConvergence = report.avg_convergence;
  const avg3d = report.trend.avg_3d;
  const trendDelta = report.trend.delta;
  const trendDirection = report.trend.direction;
  const convergenceState: ConvergenceState =
    report.projection.converging && (avgConvergence > 0 || openScope === 0)
      ? "converging"
      : avgConvergence < 0
        ? "diverging"
        : "flat";

  const projectedDaysToZero = report.projection.days_to_zero;
  const projectedZeroDate = report.projection.projected_zero_date;
  const projection = Array.isArray(report.projection.points)
    ? report.projection.points.slice(0, MAX_PROJECTION_DAYS).map((pt) => ({
        date: pt.date,
        remaining_scope: Math.max(0, Number(pt.remaining_scope) || 0),
      }))
    : [];

  return {
    unit,
    points,
    openScope,
    convergenceToday,
    closedToday,
    receivedToday,
    avgConvergence,
    avg3d,
    trendWindowDays,
    shortWindowDays,
    convergenceState,
    trendDirection,
    trendDelta,
    projectedDaysToZero,
    projectedZeroDate,
    projection,
  };
}

function convergenceBadgeLabel(state: ConvergenceState): string {
  if (state === "converging") return "Converging";
  if (state === "diverging") return "Diverging";
  return "Flat";
}

function BurndownChart({ model }: { model: BurndownViewModel }) {
  const { points, projection, avgConvergence, unit } = model;
  const unitLabel = unit === "sources" ? "sources" : "elements";

  // Geometry constants (SVG viewBox coordinates).
  const W = 820;
  const H = 340;
  const padL = 58;
  const padR = 24;
  const padT = 24;
  const zeroY = 200;
  const barBottomY = 290;
  const dateLabelY = 314;

  const plotW = W - padL - padR;
  const upperH = zeroY - padT;
  const lowerH = barBottomY - zeroY;

  const projCount = projection.length;
  const totalSlots = Math.max(1, points.length + projCount);
  const slotStep = plotW / totalSlots;
  const xAt = (idx: number) => padL + slotStep * (idx + 0.5);

  const maxScope = Math.max(
    1,
    ...points.map((p) => p.remaining_scope),
    ...projection.map((p) => p.remaining_scope),
  );
  const maxReceived = Math.max(1, ...points.map((p) => p.received));

  const yScope = (v: number) => zeroY - (Math.max(0, v) / maxScope) * upperH;
  const barHeight = (v: number) => (Math.max(0, v) / maxReceived) * (lowerH - 8);
  const barW = Math.max(8, Math.min(24, slotStep * 0.56));

  const remainingPointsStr = points
    .map((p, i) => `${xAt(i).toFixed(1)},${yScope(p.remaining_scope).toFixed(1)}`)
    .join(" ");

  const lastIdx = points.length - 1;
  const projectionPointsStr =
    lastIdx >= 0 && projection.length > 0
      ? [
          `${xAt(lastIdx).toFixed(1)},${yScope(points[lastIdx].remaining_scope).toFixed(1)}`,
          ...projection.map(
            (p, j) => `${xAt(lastIdx + 1 + j).toFixed(1)},${yScope(p.remaining_scope).toFixed(1)}`,
          ),
        ].join(" ")
      : "";

  const scopeTicks = [0, Math.round(maxScope / 2), Math.ceil(maxScope)];
  const receivedTick = Math.ceil(maxReceived);
  const projectionStroke =
    avgConvergence > 0
      ? "var(--success)"
      : avgConvergence < 0
        ? "var(--error)"
        : "var(--text-muted)";

  return (
    <div className="delivery-burndown-chart-wrap">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width="100%"
        className="delivery-burndown-svg"
        role="img"
        aria-label={`Release burndown chart (${points.length} days, ${unitLabel})`}
        data-testid="burndown-chart"
        data-unit={unit}
        data-zero-y={zeroY}
      >
        {/* Upper horizontal gridlines and Y-axis ticks for remaining open scope */}
        {scopeTicks.map((tick) => {
          const y = yScope(tick);
          return (
            <g key={`scope-${tick}`}>
              <line
                x1={padL}
                x2={W - padR}
                y1={y}
                y2={y}
                stroke="var(--border-subtle)"
                strokeDasharray={tick === 0 ? undefined : "3 3"}
              />
              <text
                x={padL - 8}
                y={y + 4}
                textAnchor="end"
                fontSize={11}
                fill="var(--text-muted)"
              >
                {tick}
              </text>
            </g>
          );
        })}

        {/* Upper Y-axis title */}
        <text
          x={14}
          y={padT + upperH / 2}
          textAnchor="middle"
          fontSize={11}
          fill="var(--text-muted)"
          transform={`rotate(-90 14 ${padT + upperH / 2})`}
        >
          Open scope ({unitLabel})
        </text>

        {/* Lower under-axis reference line & tick for received scope per day */}
        <line
          x1={padL}
          x2={W - padR}
          y1={barBottomY}
          y2={barBottomY}
          stroke="var(--border-subtle)"
          strokeDasharray="3 3"
        />
        <text
          x={padL - 8}
          y={barBottomY + 4}
          textAnchor="end"
          fontSize={11}
          fill="var(--text-muted)"
        >
          {receivedTick}
        </text>
        <text
          x={14}
          y={zeroY + lowerH / 2}
          textAnchor="middle"
          fontSize={11}
          fill="var(--text-muted)"
          transform={`rotate(-90 14 ${zeroY + lowerH / 2})`}
        >
          Received / day
        </text>

        {/* Subtle projection zone separator after last observed day */}
        {lastIdx >= 0 && projection.length > 0 && (
          <line
            x1={xAt(lastIdx) + slotStep * 0.5}
            x2={xAt(lastIdx) + slotStep * 0.5}
            y1={padT}
            y2={barBottomY}
            stroke="var(--border-subtle)"
            strokeDasharray="4 4"
          />
        )}

        {/* Under-axis bars of scope received per day (classic release burndown) */}
        {points.map((p, i) => {
          const h = barHeight(p.received);
          const x = xAt(i) - barW / 2;
          return (
            <rect
              key={`recv-${p.date}`}
              x={x}
              y={zeroY}
              width={barW}
              height={Math.max(1, h)}
              rx={2}
              fill="var(--warning)"
              fillOpacity={0.78}
              data-testid="burndown-received-bar"
              data-date={p.date}
              data-received={p.received}
            >
              <title>{`${p.date}: received ${p.received} ${unitLabel}`}</title>
            </rect>
          );
        })}

        {/* Horizontal zero baseline separating remaining scope (above) from received bars (below) */}
        <line
          x1={padL}
          x2={W - padR}
          y1={zeroY}
          y2={zeroY}
          stroke="var(--border)"
          strokeWidth={1.5}
          data-testid="burndown-zero-axis"
        />

        {/* Remaining open scope polyline */}
        {points.length > 0 && (
          <polyline
            points={remainingPointsStr}
            fill="none"
            stroke="var(--accent)"
            strokeWidth={2.5}
            strokeLinejoin="round"
            strokeLinecap="round"
            data-testid="burndown-remaining-line"
          />
        )}

        {/* Projection line from 3–7-day average convergence */}
        {projectionPointsStr && (
          <polyline
            points={projectionPointsStr}
            fill="none"
            stroke={projectionStroke}
            strokeWidth={2}
            strokeDasharray="6 4"
            strokeLinejoin="round"
            strokeLinecap="round"
            data-testid="burndown-projection-line"
          />
        )}

        {/* Daily points on the remaining open scope line */}
        {points.map((p, i) => (
          <circle
            key={`pt-${p.date}`}
            cx={xAt(i)}
            cy={yScope(p.remaining_scope)}
            r={3.5}
            fill="var(--accent)"
            stroke="var(--bg-input)"
            strokeWidth={1.2}
            data-testid="burndown-day-point"
            data-date={p.date}
            data-open-scope={p.remaining_scope}
            data-remaining-scope={p.remaining_scope}
            data-received={p.received}
            data-closed={p.closed}
            data-convergence={p.convergence}
          >
            <title>
              {`${p.date} — Open: ${p.remaining_scope}, Closed: ${p.closed}, Received: ${p.received}, Convergence: ${formatSigned(p.convergence)}`}
            </title>
          </circle>
        ))}

        {/* Projection end marker */}
        {projection.length > 0 && (
          <circle
            cx={xAt(lastIdx + projection.length)}
            cy={yScope(projection[projection.length - 1].remaining_scope)}
            r={3.5}
            fill={projectionStroke}
            data-testid="burndown-projection-end"
          >
            <title>
              {`Projected ${projection[projection.length - 1].date}: ${projection[projection.length - 1].remaining_scope} ${unitLabel}`}
            </title>
          </circle>
        )}

        {/* X-axis date labels (placed cleanly below the under-axis bar zone) */}
        {points.map((p, i) => {
          const showLabel = points.length <= 14 || i % 2 === 0 || i === points.length - 1;
          if (!showLabel) return null;
          return (
            <text
              key={`lbl-${p.date}`}
              x={xAt(i)}
              y={dateLabelY}
              textAnchor="middle"
              fontSize={10}
              fill="var(--text-muted)"
              data-testid="burndown-day-label"
            >
              {shortDateLabel(p.date)}
            </text>
          );
        })}

        {/* Final projection date label */}
        {projection.length > 0 && (
          <text
            x={xAt(lastIdx + projection.length)}
            y={dateLabelY}
            textAnchor="middle"
            fontSize={10}
            fill={projectionStroke}
            data-testid="burndown-projection-label"
          >
            {shortDateLabel(projection[projection.length - 1].date)}
          </text>
        )}
      </svg>

      <div className="delivery-burndown-legend" data-testid="burndown-legend">
        <span className="delivery-burndown-legend-item">
          <span className="delivery-burndown-swatch delivery-burndown-swatch-scope" aria-hidden="true" />
          Remaining open scope ({unitLabel})
        </span>
        <span className="delivery-burndown-legend-item">
          <span className="delivery-burndown-swatch delivery-burndown-swatch-received" aria-hidden="true" />
          Scope received / day (under axis)
        </span>
        <span className="delivery-burndown-legend-item">
          <span className="delivery-burndown-swatch delivery-burndown-swatch-projection" aria-hidden="true" />
          Projection ({model.trendWindowDays}d avg convergence)
        </span>
      </div>
    </div>
  );
}

// @implements WID-165
// @implements WID-165.render_delivery_burndown
export function DeliveryBurndown({ window }: { window: string }) {
  const mcp = useMcp();
  const [unit, setUnit] = useState<BurndownUnit>("sources");
  const [payload, setPayload] = useState<BurndownBoardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const load = useCallback(() => {
    setError(null);
    setLoading(true);
    mcp
      .callToolJson<BurndownBoardPayload>("delivery_board", { window })
      .then((res) => {
        setPayload(res);
        setLoading(false);
      })
      .catch((e) => {
        setError(String(e));
        setLoading(false);
      });
  }, [mcp, window]);

  useEffect(() => {
    load();
  }, [load]);

  const report = useMemo(() => selectBurndownSeries(payload, unit), [payload, unit]);
  const model = useMemo(
    () => (report && report.series.length > 0 ? buildBurndownViewModel(report, unit, DEFAULT_DAYS) : null),
    [report, unit],
  );

  const unitLabel = unit === "sources" ? "sources" : "elements";

  return (
    <div data-spec-id="WID-165" data-testid="delivery-burndown" className="delivery-burndown">
      <div className="delivery-burndown-toolbar">
        <div>
          <h3 className="delivery-burndown-title">
            Release Burndown &amp; Convergence KPI
          </h3>
          <span className="delivery-burndown-subtitle">
            Last {model ? model.points.length : DEFAULT_DAYS} days from the journal
          </span>
        </div>
        <div className="delivery-burndown-controls">
          <div
            role="group"
            aria-label="Burndown unit"
            data-testid="burndown-unit-switch"
            className="delivery-burndown-unit-switch"
          >
            <button
              type="button"
              className={`toolbar-btn${unit === "sources" ? " active" : ""}`}
              aria-pressed={unit === "sources"}
              onClick={() => setUnit("sources")}
              data-testid="burndown-unit-sources"
            >
              Sources
            </button>
            <button
              type="button"
              className={`toolbar-btn${unit === "elements" ? " active" : ""}`}
              aria-pressed={unit === "elements"}
              onClick={() => setUnit("elements")}
              data-testid="burndown-unit-elements"
            >
              Elements
            </button>
          </div>
          <button
            type="button"
            className="toolbar-btn"
            onClick={load}
            data-testid="burndown-refresh"
          >
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <ErrorBanner message={error} onRetry={load} />
      ) : loading && !payload ? (
        <LoadingState message="Loading burndown…" source="delivery_board" onRetry={load} />
      ) : !model ? (
        <p className="delivery-burndown-empty" data-testid="burndown-empty">
          No journal burndown data available for {unitLabel}.
        </p>
      ) : (
        <>
          <div className="delivery-burndown-kpis" data-testid="convergence-kpi">
            <div className="delivery-burndown-kpi-card" data-testid="kpi-convergence">
              <div className="delivery-burndown-kpi-label">Convergence (today)</div>
              <div
                className="delivery-burndown-kpi-value"
                data-trend={model.convergenceToday > 0 ? "positive" : model.convergenceToday < 0 ? "negative" : "neutral"}
              >
                {formatSigned(model.convergenceToday)} {unitLabel}/day
              </div>
              <div className="delivery-burndown-kpi-detail">
                Closed {model.closedToday} − Received {model.receivedToday}
              </div>
            </div>

            <div className="delivery-burndown-kpi-card" data-testid="kpi-open-scope">
              <div className="delivery-burndown-kpi-label">Open scope</div>
              <div className="delivery-burndown-kpi-value">
                {model.openScope} {unitLabel}
              </div>
              <div className="delivery-burndown-kpi-detail">
                Approved, outside backlog
              </div>
            </div>

            <div className="delivery-burndown-kpi-card" data-testid="kpi-convergence-trend">
              <div className="delivery-burndown-kpi-label">
                {model.trendWindowDays}-day trend ({model.shortWindowDays}–{model.trendWindowDays}d)
              </div>
              <div
                className="delivery-burndown-kpi-value"
                data-direction={model.convergenceState}
                data-trend-direction={model.trendDirection}
              >
                {formatSigned(model.avgConvergence)} {unitLabel}/day
              </div>
              <div className="delivery-burndown-kpi-detail">
                {convergenceBadgeLabel(model.convergenceState)} · {model.shortWindowDays}d {formatSigned(model.avg3d)} ({formatSigned(model.trendDelta)} vs {model.trendWindowDays}d)
              </div>
            </div>

            <div className="delivery-burndown-kpi-card" data-testid="kpi-projection">
              <div className="delivery-burndown-kpi-label">Projection</div>
              <div className="delivery-burndown-kpi-value">
                {model.projectedDaysToZero !== null
                  ? model.projectedDaysToZero === 0
                    ? "0 days"
                    : `~${model.projectedDaysToZero} days to 0`
                  : "Not converging"}
              </div>
              <div className="delivery-burndown-kpi-detail">
                {model.projectedZeroDate
                  ? `Target date ${model.projectedZeroDate}`
                  : "Average convergence ≤ 0"}
              </div>
            </div>
          </div>

          <BurndownChart model={model} />
        </>
      )}
    </div>
  );
}
