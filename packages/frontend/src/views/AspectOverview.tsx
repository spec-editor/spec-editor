"use client";

/**
 * AspectOverview — the design × image view for an aspect (or no selection):
 * top-level elements first, click to expand one level, breadcrumbs back.
 * Links are bundled into one counted edge per node pair, listed beside the
 * nodes so neither legend nor minimap can cover them.
 *
 * @implements WID-081
 * @implements WID-085
 * @implements WID-086
 * @implements WID-128
 * @implements WID-129
 */
import { textOn } from "../styles/theme";
import { useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { AspectHealthBars } from "./AspectHealthBars";
import { useMetrics } from "@/mcp/useMetrics";
import { noDataAspects } from "@/graph/aspectHealth";
import { buildAspectOverview, type OverviewEdge } from "@/graph/aspectOverview";
import { countLabel } from "@/graph/countLabel";
import type { ElementSummary, GraphModel, HealthStatus } from "@/graph/types";

export interface AspectOverviewProps {
  elements: ElementSummary[];
  model: GraphModel;
  /** Selected aspect name, or null when nothing is selected. */
  aspect: string | null;
  onSelect: (id: string) => void;
}

/** Theme status colours per health state (see --success/--warning/--error/--info). */
const HEALTH_FILL: Record<HealthStatus, string> = {
  ok: "var(--success)",
  violated: "var(--error)",
  affected: "var(--warning)",
  hole: "var(--info)",
  bug: "var(--health-bug)",
  deprecated: "var(--text-muted)",
};

/** One-line meaning of each health state, shown in the legend. */
const HEALTH_MEANING: Record<HealthStatus, string> = {
  violated: "an open bug violates it",
  affected: "implements a violated element",
  hole: "requirement with no code and no test",
  deprecated: "status deprecated",
  ok: "no open bug, no gap",
  bug: "an open bug",
};
const NO_DATA_FILL = "var(--text-muted)";

const edgeKey = (e: OverviewEdge) => `${e.source}>${e.target}>${e.relType}${e.state ? `>${e.state}` : ""}`;

/** @implements REQ-217 -- a violates link is red while its defect is open, amber once fix_verified. */
export function overviewEdgeStroke(e: Pick<OverviewEdge, "relType" | "state">): string {
  if (e.relType !== "violates") return "var(--accent)";
  return e.state === "fix_verified" ? "var(--warning)" : "var(--error)";
}
const LEGEND_ORDER: HealthStatus[] = ["violated", "affected", "hole", "deprecated", "ok", "bug"];

interface Box { x: number; y: number; w: number; h: number }

const hits = (a: Box, b: Box) =>
  Math.abs(a.x - b.x) * 2 < a.w + b.w && Math.abs(a.y - b.y) * 2 < a.h + b.h;

const W = 1000;
const H = 520;

export function AspectOverview({ elements, model, aspect, onSelect }: AspectOverviewProps) {
  const mcp = useMcp();
  // Path of expanded element ids; empty = the top level.
  const [path, setPath] = useState<string[]>([]);
  const [prevAspect, setPrevAspect] = useState(aspect);
  const [titles, setTitles] = useState<Record<string, string>>({});
  const [declared, setDeclared] = useState<string[]>([]);
  if (prevAspect !== aspect) {
    setPrevAspect(aspect);
    setPath([]);
  }
  useEffect(() => {
    let live = true;
    mcp
      .callToolJson<{ aspects?: Array<{ name: string; title: string }> }>("get_methodology", {})
      .then((m) => {
        if (!live) return;
        setTitles(Object.fromEntries((m.aspects ?? []).map((a) => [a.name, a.title])));
        setDeclared((m.aspects ?? []).map((a) => a.name));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [mcp]);
  const aspectLabel = (name: string) => titles[name] ?? name.replace(/_/g, " ");
  const titleOf = useMemo(() => new Map(elements.map((e) => [e.id, e.title || e.id])), [elements]);

  const parent = path.length ? path[path.length - 1] : null;
  // WID-086: the health rows show the code/test figures, so the overview is a
  // place where metrics are on screen (REQ-039) and starts the one shared call.
  const { metrics } = useMetrics(mcp, elements.length > 0);
  const noData = useMemo(() => noDataAspects(metrics?.coverage_by_aspect), [metrics]);
  const overview = useMemo(
    () => buildAspectOverview(elements, model, { aspect, parent }, noData, declared),
    [elements, model, aspect, parent, noData, declared],
  );

  const layout = useMemo(() => {
    const nodes = overview.nodes;
    const maxSize = Math.max(1, ...nodes.map((n) => n.size));
    // One node per aspect runs left to right in a single row.
    const topLevel = aspect === null && parent === null;
    const cols = topLevel ? Math.max(1, nodes.length) : Math.max(1, Math.ceil(Math.sqrt((nodes.length * W) / H)));
    const rows = Math.max(1, Math.ceil(nodes.length / cols));
    const cw = W / cols;
    const ch = H / rows;
    const pos = new Map<string, { x: number; y: number; w: number; h: number }>();
    nodes.forEach((n, i) => {
      // Area grows linearly with descendant count (side ~ sqrt(area)).
      const k = 0.45 + 0.5 * Math.sqrt(n.size / maxSize);
      const w = (cw - 12) * k;
      const h = (topLevel ? Math.min(ch, 150) - 12 : ch - 12) * k;
      pos.set(n.id, { x: (i % cols) * cw + cw / 2, y: Math.floor(i / cols) * ch + ch / 2, w, h });
    });
    return pos;
  }, [overview, aspect, parent]);
  const maxCount = Math.max(1, ...overview.edges.map((e) => e.count));
  const usedHealth = LEGEND_ORDER.filter((h) => h !== "bug" || overview.nodes.some((n) => n.health === "bug"));

  // Edge labels: the first spot along (or beside) the line clear of every node and earlier label.
  // @implements WID-085 — no label overlaps a node or another label.
  const labels = useMemo(() => {
    const taken: Box[] = [...layout.values()];
    const out = new Map<string, { x: number; y: number; text: string }>();
    for (const e of overview.edges) {
      const a = layout.get(e.source);
      const b = layout.get(e.target);
      if (!a || !b) continue;
      const text = `${e.relType}${e.state === "fix_verified" ? " (fix verified)" : ""} ×${e.count}`;
      // Reserve the box a wide sans fallback (e.g. DejaVu Sans, ~0.7em per glyph,
      // ~1.4em line box) paints at 12px, so the drawn text never spills onto a node.
      const size = { w: text.length * 8.5 + 12, h: 24 };
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const len = Math.hypot(dx, dy) || 1;
      let spot: Box | null = null;
      for (const off of [0, 14, -14, 28, -28, 42, -42, 70, -70, 100, -100, 130, -130, 160, -160]) {
        for (const t of [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8]) {
          const c = { x: a.x + dx * t - (dy / len) * off, y: a.y + dy * t + (dx / len) * off, ...size };
          if (c.x - c.w / 2 < 0 || c.x + c.w / 2 > W || c.y - c.h / 2 < 0 || c.y + c.h / 2 > H) continue;
          if (!taken.some((o) => hits(c, o))) { spot = c; break; }
        }
        if (spot) break;
      }
      if (!spot) continue;
      taken.push(spot);
      out.set(edgeKey(e), { x: spot.x, y: spot.y, text });
    }
    return out;
  }, [overview, layout]);

  const open = (target: string | null, kind: string) => {
    if (!target || kind === "more") return;
    if (kind === "aspect") onSelect(target);
    else setPath((p) => [...p, target]);
  };

  return (
    <div className="aspect-overview" data-spec-id="WID-081" data-testid="aspect-overview">
      <nav className="diagram-breadcrumbs" data-testid="aspect-overview-breadcrumbs">
        <button className="diagram-breadcrumb" onClick={() => setPath([])}>
          {aspect ? aspectLabel(aspect) : "All aspects"}
        </button>
        {path.map((id, i) => (
          <span key={id} className="diagram-breadcrumb-item">
            <span className="diagram-breadcrumb-sep">/</span>
            <button className="diagram-breadcrumb" onClick={() => setPath(path.slice(0, i + 1))}>
              {titleOf.get(id) ?? id}
            </button>
          </span>
        ))}
      </nav>
      <svg
        className="aspect-overview-canvas"
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="xMidYMid meet"
        data-testid="aspect-overview-canvas"
      >
        <g data-testid="aspect-overview-edges">
          {overview.edges.map((e) => {
            const a = layout.get(e.source);
            const b = layout.get(e.target);
            if (!a || !b) return null;
            return (
              <g key={edgeKey(e)} data-testid="aspect-overview-edge" data-rel-type={e.relType} data-state={e.state}>
                <path
                  d={`M${a.x},${a.y} L${b.x},${b.y}`}
                  stroke={overviewEdgeStroke(e)}
                  strokeOpacity={0.6}
                  strokeWidth={1 + (5 * e.count) / maxCount}
                  fill="none"
                />
              </g>
            );
          })}
        </g>
        {overview.nodes.map((n) => {
          const p = layout.get(n.id);
          if (!p) return null;
          const fill = n.noData ? NO_DATA_FILL : HEALTH_FILL[n.health];
          const label = n.kind === "aspect" ? aspectLabel(n.label) : n.kind === "element" ? titleOf.get(n.id) ?? n.label : n.label;
          const max = Math.max(4, Math.floor(p.w / 7));
          const shown = label.length > max ? `${label.slice(0, max - 1)}…` : label;
          return (
            <g
              key={n.id}
              data-testid="aspect-overview-node"
              data-aspect={n.kind === "aspect" ? n.id : undefined}
              data-element-id={n.kind === "element" ? n.id : undefined}
              className={`aspect-overview-node health-${n.noData ? "nodata" : n.health}`}
              // CSS background/color mirror the rect fill and text fill, so contrast checks read the painted colours (WID-086).
              style={{ cursor: n.kind === "more" ? "default" : "pointer", background: fill, color: textOn(fill) }}
              onClick={() => open(n.target, n.kind)}
              onDoubleClick={() => n.target && n.kind === "element" && onSelect(n.target)}
            >
              <title>{n.kind === "more" ? label : `${label} — ${countLabel(n.size, "descendants", overview.total, "shown")}`}</title>
              <rect x={p.x - p.w / 2} y={p.y - p.h / 2} width={p.w} height={p.h} rx={6} fill={fill} strokeDasharray={n.noData ? "4 3" : undefined} stroke={n.noData ? "var(--border)" : undefined} />
              <text x={p.x} y={p.y} textAnchor="middle" fontSize={13} fill="currentColor">
                {shown}
                {n.kind !== "more" && (
                  <tspan x={p.x} dy={16}>
                    {n.noData ? "no data " : ""}({n.size})
                  </tspan>
                )}
              </text>
            </g>
          );
        })}
        <g data-testid="aspect-overview-edge-labels">
          {overview.edges.map((e) => {
            const l = labels.get(edgeKey(e));
            if (!l) return null;
            return (
              <text
                key={edgeKey(e)}
                data-testid="aspect-overview-edge-label"
                x={l.x}
                y={l.y + 4}
                fill="var(--text)"
                fontSize={12}
                textAnchor="middle"
                stroke="var(--bg)"
                strokeWidth={3}
                paintOrder="stroke"
              >
                {l.text}
              </text>
            );
          })}
        </g>
      </svg>
      <ul className="aspect-overview-legend" data-testid="aspect-overview-legend">
        {usedHealth.map((h) => (
          <li key={h}>
            <span className="aspect-overview-swatch" style={{ background: HEALTH_FILL[h] }} />
            {h} <small>— {HEALTH_MEANING[h]}</small>
          </li>
        ))}
        {overview.nodes.some((n) => n.noData) && (
          <li>
            <span className="aspect-overview-swatch" style={{ background: NO_DATA_FILL }} />
            {/* The key matches the node's health-nodata class, as the other entries do (WID-085). */}
            nodata <small>— no data: no @implements marker and no verify record</small>
          </li>
        )}
      </ul>
      {!aspect && !path.length && (
        <AspectHealthBars elements={elements} model={model} aspectLabel={aspectLabel} coverage={metrics?.coverage_by_aspect} onSelect={onSelect} />
      )}
    </div>
  );
}
