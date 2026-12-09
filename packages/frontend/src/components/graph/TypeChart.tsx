"use client";

/**
 * TypeChart — the chart renderer of the pie and sankey diagram types, drawn
 * in the Editor's canvas cell in place of the node canvas.
 *
 * @implements COM-1223 — pie: counts by status; sankey: relation counts between groups.
 */
import { pieSlices, sankeyFlows } from "@/graph/typeProfiles";
import type { GraphModel } from "@/graph/types";

const COLORS = ["--accent", "--success", "--warning", "--error", "--info", "--status-info", "--pipeline-nodata"];
const color = (i: number) => `var(${COLORS[i % COLORS.length]})`;
const R = 120;

function arc(from: number, to: number): string {
  const point = (share: number) => {
    const angle = 2 * Math.PI * share - Math.PI / 2;
    return `${(R * Math.cos(angle)).toFixed(2)} ${(R * Math.sin(angle)).toFixed(2)}`;
  };
  return `M0 0 L${point(from)} A${R} ${R} 0 ${to - from > 0.5 ? 1 : 0} 1 ${point(to)} Z`;
}

function Pie({ model }: { model: GraphModel }) {
  const slices = pieSlices(model);
  const total = slices.reduce((sum, s) => sum + s.count, 0);
  let from = 0;
  return (
    <svg viewBox={`${-R - 10} ${-R - 10} ${2 * R + 220} ${2 * R + 20}`} width="560" role="img" aria-label="Pie">
      {slices.map((slice, i) => {
        const to = from + slice.count / total;
        const shape =
          slices.length === 1 ? (
            <circle r={R} fill={color(i)} />
          ) : (
            <path d={arc(from, to)} fill={color(i)} stroke="var(--bg)" />
          );
        from = to;
        return (
          <g key={slice.label} data-testid="type-chart-slice" data-label={slice.label} data-count={slice.count}>
            {shape}
            <rect x={R + 30} y={-R + i * 24} width="12" height="12" fill={color(i)} />
            <text x={R + 50} y={-R + i * 24 + 11} fontSize="13" fill="var(--text)">
              {slice.label} · {slice.count}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

function Sankey({ model }: { model: GraphModel }) {
  const flows = sankeyFlows(model);
  const max = Math.max(1, ...flows.map((f) => f.count));
  return (
    <svg viewBox={`0 0 560 ${Math.max(1, flows.length) * 44 + 10}`} width="560" role="img" aria-label="Sankey">
      {flows.map((flow, i) => (
        <g key={`${flow.source} ${flow.target}`} data-testid="type-chart-flow" data-count={flow.count}>
          <text x="0" y={i * 44 + 26} fontSize="13" fill="var(--text)">
            {flow.source}
          </text>
          <line
            x1="150"
            x2="410"
            y1={i * 44 + 22}
            y2={i * 44 + 22}
            stroke={color(i)}
            strokeWidth={4 + (24 * flow.count) / max}
          />
          <text x="420" y={i * 44 + 26} fontSize="13" fill="var(--text)">
            {flow.target} · {flow.count}
          </text>
        </g>
      ))}
    </svg>
  );
}

export function TypeChart({ type, model }: { type: string; model: GraphModel }) {
  return (
    <div
      data-spec-id="CON-186"
      data-testid="type-chart"
      data-chart-type={type}
      style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100%" }}
    >
      {type === "sankey" ? <Sankey model={model} /> : <Pie model={model} />}
    </div>
  );
}
