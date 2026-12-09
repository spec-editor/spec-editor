"use client";

/**
 * ViewLegend — the legend every graphical view (Timeline, Trace map, org
 * graph) renders inside its own area.
 *
 * @implements REQ-056 — the legend is always visible (no hover), sits within
 * the view's area, explains the colours, node shapes and edge types in use,
 * and lists only the notations present in the data currently displayed:
 * callers pass `activeKeys` derived from the *filtered* model, so changing a
 * filter recomputes the legend. The entries themselves — key, mark, colour,
 * wording — come from `config/ui-presentation.json`, not from this
 * component, so all three views explain the same notation the same way.
 *
 * No `data-spec-id` here: REQ-056 is a project requirement, not a
 * screen/widget/control, and the markup contract only accepts UI element
 * ids. The legend is part of its host view's area and carries that view's
 * marker through its parent.
 */
import { legendEntries, uiText, type LegendEntry, type LegendView } from "@/config/uiPresentation";

export interface ViewLegendProps {
  view: LegendView;
  /** Notation keys occurring in the currently displayed data set. */
  activeKeys: Iterable<string>;
  className?: string;
}

function LegendMarkSample({ entry }: { entry: LegendEntry }) {
  const { mark, color } = entry;
  if (mark === "line" || mark === "dashed") {
    return (
      <span
        className={`view-legend-mark view-legend-mark--${mark}`}
        style={{ borderTopColor: color }}
        aria-hidden="true"
      />
    );
  }
  if (mark === "node" || mark === "node-bug") {
    return (
      <span
        className={`view-legend-mark view-legend-mark--${mark === "node-bug" ? "node-bug" : "node"}`}
        style={{
          borderColor: color,
          background: mark === "node-bug" ? "rgba(244, 67, 54, 0.12)" : undefined,
        }}
        aria-hidden="true"
      />
    );
  }
  if (mark === "cluster") {
    return (
      <span className="view-legend-mark view-legend-mark--cluster" style={{ borderColor: color }} aria-hidden="true">
        n
      </span>
    );
  }
  return (
    <span className="view-legend-mark view-legend-mark--swatch" style={{ background: color }} aria-hidden="true" />
  );
}

export function ViewLegend({ view, activeKeys, className }: ViewLegendProps) {
  const entries = legendEntries(view, activeKeys);
  if (entries.length === 0) return null;

  return (
    <div className={`view-legend ${className || ""}`} data-testid={`legend-${view}`}>
      <span className="view-legend-title">{uiText("legendTitle")}</span>
      <ul className="view-legend-items">
        {entries.map((entry) => (
          <li key={entry.key} className="view-legend-item" data-legend-key={entry.key}>
            <LegendMarkSample entry={entry} />
            <span className="view-legend-label">{entry.label}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
