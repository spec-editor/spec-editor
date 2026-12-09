"use client";

/**
 * AspectHealthBars — one row per aspect: element count, a proportional health
 * bar with a count per segment, code/test coverage percentages, ordered by
 * problem count. Clicking a segment or a coverage figure lists exactly the
 * counted elements (id, title, reason); clicking a row opens the element.
 *
 * @implements WID-128
 * @implements WID-129
 */
import { useMemo, useState } from "react";
import { BAR_STATES, buildAspectHealth, type CountedElement } from "@/graph/aspectHealth";
import { metricFigure } from "@/graph/aspectHealth";
import { textOn } from "@/styles/theme";
import type { AspectCoverage } from "@/mcp/useMetrics";
import type { ElementSummary, GraphModel } from "@/graph/types";

export interface AspectHealthBarsProps {
  elements: ElementSummary[];
  model: GraphModel;
  aspectLabel: (name: string) => string;
  /** run_metrics rows: the code (@implements markers) and test (passed acceptance) figures. */
  coverage?: AspectCoverage[];
  onSelect: (id: string) => void;
}

const FILL: Record<(typeof BAR_STATES)[number], string> = {
  violated: "var(--error)",
  affected: "var(--warning)",
  hole: "var(--info)",
  deprecated: "var(--text-muted)",
  ok: "var(--success)",
};

interface Picked {
  key: string;
  heading: string;
  rows: CountedElement[];
}

export function AspectHealthBars({ elements, model, aspectLabel, coverage, onSelect }: AspectHealthBarsProps) {
  const rows = useMemo(() => buildAspectHealth(elements, model, model.bound), [elements, model]);
  const [picked, setPicked] = useState<Picked | null>(null);
  const pick = (next: Picked) => setPicked((cur) => (cur?.key === next.key ? null : next));

  return (
    <div className="aspect-health" data-spec-id="WID-128" data-testid="aspect-health">
      <div className="aspect-health-rows">
        {rows.map((r) => (
          <div key={r.aspect} className="aspect-health-row" data-testid="aspect-health-row" data-aspect={r.aspect}>
            <span className="aspect-health-name">
              {aspectLabel(r.aspect)} <span data-testid="aspect-health-count">({r.count})</span>
            </span>
            <span className="aspect-health-bar" role="group" aria-label={`${aspectLabel(r.aspect)} health`}>
              {BAR_STATES.filter((s) => r.segments[s].length > 0).map((s) => (
                <button
                  key={s}
                  type="button"
                  data-testid="aspect-health-segment"
                  data-state={s}
                  className="aspect-health-segment"
                  style={{ flex: r.segments[s].length, background: FILL[s], color: textOn(FILL[s]) }}
                  title={`${s}: ${r.segments[s].length}`}
                  onClick={() => pick({ key: `${r.aspect}/${s}`, heading: `${aspectLabel(r.aspect)} · ${s}`, rows: r.segments[s] })}
                >
                  {r.segments[s].length}
                </button>
              ))}
            </span>
            {(["code", "tests"] as const).map((k) => {
              const fig = metricFigure(coverage?.find((c) => c.aspect_id === r.aspect), k);
              return (
              <button
                key={k}
                type="button"
                className="aspect-health-coverage"
                data-testid={`aspect-health-${k}`}
                disabled={fig.pct === null}
                title={`Requirements without ${k === "code" ? "code" : "a test"}: ${r[k].missing.length}`}
                onClick={() =>
                  pick({
                    key: `${r.aspect}/${k}`,
                    heading: `${aspectLabel(r.aspect)} · not reached by ${k === "code" ? "code" : "tests"}`,
                    rows: r[k].missing,
                  })
                }
              >
                {k} {fig.pct === null ? "no data" : `${fig.pct}% (${fig.covered} of ${fig.total})`}
              </button>
              );
            })}
          </div>
        ))}
      </div>
      {picked && (
        <div className="aspect-health-list" data-spec-id="WID-129" data-testid="aspect-health-list" data-count={picked.rows.length}>
          <h4>
            {picked.heading} ({picked.rows.length})
          </h4>
          <div>
            {picked.rows.map((e) => (
              <div key={e.id}>
                <button type="button" data-testid="aspect-health-list-row" onClick={() => onSelect(e.id)}>
                  <b>{e.id}</b> {e.title} — <span>{e.reason}</span>
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
