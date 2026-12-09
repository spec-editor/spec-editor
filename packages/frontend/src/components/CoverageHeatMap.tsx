/**
 * CoverageHeatMap — the Metrics tab's per-aspect coverage grid (WID-060).
 *
 * One row per aspect, colored red(0%)->green(100%) in discrete steps with
 * the percentage always printed in the cell too, so the reading doesn't
 * depend on distinguishing the hues (color-blind readability). An aspect
 * with no elements yet renders as a grey cell with a dash instead of an
 * error.
 *
 * Takes its data as the `aspects` prop — the same `coverage_by_aspect`
 * array the Metrics tab already got from its one shared `run_metrics` call
 * (`useMetrics`, see ValidationPanel.tsx). This component makes no tool
 * call of its own.
 *
 * @implements WID-060
 *
 * SCR-008 AC-3: when `onAspectClick` is passed, each non-empty aspect's
 * cell becomes a `role="button"` entry point (clickable and Enter/Space-
 * activatable) into the requirements tree, filtered to that aspect's
 * uncovered elements — wired up by `ValidationPanel.tsx`. An aspect with
 * no elements yet stays inert (there's nothing to navigate to). A clickable
 * cell carries an `aria-label` (the same text as its hover tooltip) and a
 * hover/`:focus-visible` style (`.coverage-heatmap-cell-clickable` below).
 */
"use client";

import type { AspectCoverage } from "@/mcp/useMetrics";
import { uiText } from "@/config/uiPresentation";
import { colors, font, radii, spacing } from "@/styles/theme";

interface Props {
  aspects: AspectCoverage[];
  /** SCR-008 AC-3 — called with the clicked aspect's id. Omit to keep the
   * cells as plain (non-interactive) data. */
  onAspectClick?: (aspectId: string) => void;
}

/** Coverage-ratio buckets, red at 0% to green at 100% — five discrete
 * gradations (the requirement asks for at least four). */
const COVERAGE_STEPS: { max: number; color: string }[] = [
  { max: 0.2, color: "var(--heat-0)" },
  { max: 0.4, color: "var(--heat-1)" },
  { max: 0.6, color: "var(--heat-2)" },
  { max: 0.8, color: "var(--heat-3)" },
  { max: Infinity, color: "var(--heat-4)" },
];

const EMPTY_CELL_COLOR = "var(--heat-empty)";

function coverageColor(ratio: number): string {
  const step = COVERAGE_STEPS.find((s) => ratio <= s.max);
  return (step ?? COVERAGE_STEPS[COVERAGE_STEPS.length - 1]).color;
}

export function CoverageHeatMap({ aspects, onAspectClick }: Props) {
  if (aspects.length === 0) return null;

  return (
    <div style={S.container} data-spec-id="WID-060">
      <h4 style={S.title} tabIndex={0} data-tip={uiText("heatMapTip")} data-testid="coverage-heatmap-title">Coverage Heat Map by Aspect<span aria-hidden="true"> ⓘ</span></h4>
      <div style={S.rows}>
        {aspects.map((a) => {
          const empty = a.total_elements === 0 || a.coverage_ratio === null;
          const pct = empty ? null : Math.round((a.coverage_ratio as number) * 100);
          const tip = empty
            ? `${a.aspect_name}: no elements yet`
            : `${a.aspect_name}: ${a.covered_elements}/${a.total_elements} covered, ${a.uncovered_count} without links — click to open the tree filtered to them.`;
          const interactive = !empty && !!onAspectClick;
          return (
            <div key={a.aspect_id} style={S.row}>
              <span style={S.label}>{a.aspect_name}</span>
              <div
                className={interactive ? "coverage-heatmap-cell-clickable" : undefined}
                style={{
                  ...S.cell,
                  background: empty ? EMPTY_CELL_COLOR : coverageColor(a.coverage_ratio as number),
                  cursor: interactive ? "pointer" : undefined,
                }}
                data-tip={tip}
                data-testid={`coverage-cell-${a.aspect_id}`}
                role={interactive ? "button" : undefined}
                tabIndex={interactive ? 0 : undefined}
                aria-label={interactive ? tip : undefined}
                onClick={interactive ? () => onAspectClick!(a.aspect_id) : undefined}
                onKeyDown={
                  interactive
                    ? (e) => {
                        if (e.key !== "Enter" && e.key !== " ") return;
                        e.preventDefault();
                        onAspectClick!(a.aspect_id);
                      }
                    : undefined
                }
              >
                {empty ? "—" : `${pct}%`}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

const S = {
  container: {
    width: "100%",
    marginTop: spacing.md,
    padding: spacing.lg,
    background: "rgba(255,255,255,0.02)",
    borderRadius: radii.lg,
  },
  title: {
    margin: "0 0 10px 0",
    fontSize: font.size.md,
    color: colors.text.muted,
    textTransform: "uppercase" as const,
  },
  rows: { display: "flex", flexDirection: "column" as const, gap: spacing.sm },
  row: { display: "flex", alignItems: "center", gap: spacing.md },
  label: {
    fontSize: font.size.sm,
    color: colors.text.tertiary,
    minWidth: 120,
  },
  cell: {
    flex: 1,
    padding: `${spacing.xs}px ${spacing.md}px`,
    borderRadius: radii.sm,
    textAlign: "center" as const,
    fontSize: font.size.sm,
    fontWeight: 700,
    color: "var(--on-accent)",
    textShadow: "0 1px 1px rgba(0,0,0,0.5)",
  },
} satisfies Record<string, React.CSSProperties>;
