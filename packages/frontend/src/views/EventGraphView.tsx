"use client";

/**
 * Run × dynamic view (`?time=run&media=dynamic`): a graph of operation events
 * over the observation window — one bar per time bin, stacked by level, with
 * a legend. One `summarize_runtime` call per window; zooming changes the
 * window and reloads. Clicking a bin opens run × text at that time (`at`).
 *
 * @implements WID-100
 * @implements COM-1160 — a selected KPI also plots its `kpi_values` history.
 * @implements CON-046 — zoom buttons and bin click below.
 * @implements REQ-416 — one summarize_runtime call per window; no inbox poll (REQ-417) runs under this view.
 * @implements COM-1492 — the root marker stays mounted with «no events in this window» when the window is empty.
 */
import { useEffect, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { useMcp } from "@/mcp/McpContext";
import { axisEligibleViews, viewForAxes } from "@/components/ViewSwitcher";
import { KpiHistoryPlot } from "@/views/kpi/KpiViews";
import { formatWhen } from "@/views/board/DeliveryColumns";
import { windowSince } from "./runFacts";

const LEVELS = ["error", "warn", "info", "debug", "trace"] as const;
const LEVEL_COLOR: Record<string, string> = {
  error: "var(--log-error)",
  warn: "var(--log-warn)",
  info: "var(--log-info)",
  debug: "var(--log-debug)",
  trace: "var(--log-trace)",
};
const TARGET_BINS = 48;
const HOUR = 3600;

interface Bin {
  start: string;
  counts: Record<string, number>;
}
interface Summary {
  bin_seconds: number;
  event_count: number;
  bins: Bin[];
}

function windowSeconds(window: string): number {
  const m = /^(\d+)([hdw])$/.exec(window) ?? /^(\d+)([hdw])$/.exec("24h")!;
  return Number(m[1]) * { h: HOUR, d: 24 * HOUR, w: 7 * 24 * HOUR }[m[2] as "h" | "d" | "w"];
}

function formatWindow(seconds: number): string {
  const hours = Math.max(1, Math.round(seconds / HOUR));
  return hours % 24 === 0 ? `${hours / 24}d` : `${hours}h`;
}

export function EventGraphView({ selectedId, setViewMode, window: win, setWindow }: ViewComponentProps) {
  const mcp = useMcp();
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [range, setRange] = useState<{ since: string; until: string } | null>(null);
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    setData(null);
    setError(null);
    const span = range ? Math.max(1, (Date.parse(range.until) - Date.parse(range.since)) / 1000) : windowSeconds(win);
    mcp
      .callToolJson<Summary & { error?: string }>("summarize_runtime", {
        ...(selectedId ? { element: selectedId } : {}),
        since: range ? range.since : windowSince(win),
        ...(range ? { until: range.until } : {}),
        bin_seconds: Math.max(1, Math.ceil(span / TARGET_BINS)),
      })
      .then((r) => {
        if (!live) return;
        if (r.error) setError(r.error);
        else setData(r);
      })
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [mcp, win, selectedId, range]);

  const zoom = (factor: number) => {
    setRange(null);
    setWindow?.(formatWindow(windowSeconds(win) * factor));
  };

  const openAt = (bin: Bin) => {
    const url = new URL(window.location.href);
    url.searchParams.set("at", bin.start);
    window.history.replaceState(window.history.state, "", url);
    const target = viewForAxes(axisEligibleViews(), "run", "text", "time");
    if (target) setViewMode(target);
  };

  // Dragging across bins i..j zooms into that range: one new summarize_runtime call.
  const finishDrag = (j: number) => {
    const i = dragFrom;
    setDragFrom(null);
    if (i === null || i === j) return;
    const [a, b] = i < j ? [i, j] : [j, i];
    const width = (data?.bin_seconds ?? 1) * 1000;
    setRange({ since: bins[a].start, until: new Date(Date.parse(bins[b].start) + width).toISOString() });
  };

  const bins = data?.bins ?? [];
  const max = Math.max(1, ...bins.map((b) => Object.values(b.counts).reduce((a, n) => a + n, 0)));
  const levels = LEVELS.filter((l) => bins.some((b) => b.counts[l]));
  const ticks = [...new Set([0, 0.25, 0.5, 0.75, 1].map((f) => Math.round(max * f)))];
  const timeTicks = [0, Math.floor((bins.length - 1) / 2), bins.length - 1].filter((i, k, a) => a.indexOf(i) === k);
  const hovered = hover === null ? null : bins[hover];

  return (
    <div data-testid="view-event-graph" data-spec-id="WID-100">
      <div className="event-graph-toolbar">
        <button type="button" className="toolbar-btn" data-testid="event-graph-zoom-in" onClick={() => zoom(0.5)} disabled={windowSeconds(win) <= HOUR}>
          Zoom in
        </button>
        <button type="button" className="toolbar-btn" data-testid="event-graph-zoom-out" onClick={() => zoom(2)}>
          Zoom out
        </button>
        <span className="event-graph-window" data-testid="event-graph-window">{win}</span>
      </div>
      {selectedId && <KpiHistoryPlot elementId={selectedId} />}
      {error ? (
        <p data-testid="event-graph-error">{error}</p>
      ) : !data ? (
        <p data-testid="event-graph-loading">Loading…</p>
      ) : bins.length === 0 ? (
        <div className="empty-state" data-testid="event-graph-empty">
          <p>{selectedId ? `${selectedId} has no events in this window (${win}).` : "no events in this window"}</p>
          <button type="button" className="toolbar-btn" data-testid="event-graph-widen" onClick={() => zoom(2)}>
            Widen window to {formatWindow(windowSeconds(win) * 2)}
          </button>
        </div>
      ) : (
        <>
          {/* @implements REQ-403 — the axis title sits above the top tick, whose label is centred on the axis top. */}
          <div style={{ display: "flex", gap: 6, position: "relative", paddingTop: 30 }}>
            <div data-testid="event-graph-axis-y" style={{ position: "relative", width: 44, height: 220, flexShrink: 0, fontSize: "0.8em", color: "var(--text-dim)" }}>
              <span style={{ position: "absolute", bottom: "100%", right: 0, marginBottom: 10, lineHeight: 1.2 }}>events</span>
              {ticks.map((t) => (
                <span key={t} data-testid="event-graph-tick-y" style={{ position: "absolute", right: 0, bottom: `${(t / max) * 100}%`, transform: "translateY(50%)" }}>
                  {t}
                </span>
              ))}
            </div>
            <div style={{ flex: 1 }}>
              <div data-testid="event-graph-bins" onMouseLeave={() => setHover(null)} style={{ display: "flex", alignItems: "flex-end", gap: 2, height: 220, borderLeft: "1px solid var(--border)", borderBottom: "1px solid var(--border)" }}>
                {bins.map((b, idx) => (
                  <button
                    key={b.start}
                    type="button"
                    data-testid="event-graph-bin"
                    data-bin-start={b.start}
                    onMouseEnter={() => setHover(idx)}
                    onFocus={() => setHover(idx)}
                    onBlur={() => setHover(null)}
                    onMouseDown={() => setDragFrom(idx)}
                    onMouseUp={() => finishDrag(idx)}
                    onClick={() => openAt(b)}
                    style={{ flex: 1, display: "flex", flexDirection: "column-reverse", height: "100%", padding: 0, border: 0, background: "none", cursor: "pointer", justifyContent: "flex-start" }}
                  >
                    {LEVELS.filter((l) => b.counts[l]).map((l) => (
                      <span key={l} data-level={l} style={{ display: "block", background: LEVEL_COLOR[l], height: `${(b.counts[l] / max) * 100}%` }} />
                    ))}
                  </button>
                ))}
              </div>
              <div data-testid="event-graph-axis-x" style={{ position: "relative", height: 18, fontSize: "0.8em", color: "var(--text-dim)" }}>
                {timeTicks.map((i) => (
                  <span
                    key={i}
                    data-testid="event-graph-tick-x"
                    style={{ position: "absolute", left: `${((i + 0.5) / bins.length) * 100}%`, transform: "translateX(-50%)", whiteSpace: "nowrap" }}
                  >
                    {formatWhen(bins[i].start)}
                  </span>
                ))}
              </div>
              <div style={{ textAlign: "center", fontSize: "0.8em", color: "var(--text-dim)" }}>time</div>
            </div>
            {hovered && (
              <div data-testid="event-graph-tooltip" role="tooltip" style={{ position: "absolute", top: 18, right: 0, padding: "4px 8px", background: "var(--bg-panel)", border: "1px solid var(--border)", fontSize: "0.85em", pointerEvents: "none" }}>
                <div title={hovered.start}>{formatWhen(hovered.start)}</div>
                {LEVELS.filter((l) => hovered.counts[l]).map((l) => (
                  <div key={l} data-testid="event-graph-tooltip-level">{`${l} ${hovered.counts[l]}`}</div>
                ))}
              </div>
            )}
          </div>
          <ul data-testid="event-graph-legend" style={{ display: "flex", gap: 12, listStyle: "none", padding: 0 }}>
            {levels.map((l) => (
              <li key={l}>
                <span style={{ display: "inline-block", width: 10, height: 10, background: LEVEL_COLOR[l], marginRight: 4 }} />
                {l}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
