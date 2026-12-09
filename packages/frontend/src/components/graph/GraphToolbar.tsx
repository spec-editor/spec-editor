"use client";

/**
 * GraphToolbar — filter controls for a graph view: aspect/relType toggle
 * chips, search, "only unhealthy" / "only holes", neighborhood depth for the
 * selected node, a "fit" button, and node/edge counts.
 *
 * @implements REQ-055 — every caption, tooltip and counter here is read from
 * `config/ui-presentation.json` through `uiText`, in the one declared
 * interface language. Hard-coding a caption is what put this toolbar's
 * English labels next to the Russian legend and start-budget bar of the same
 * Trace map screen; with the labels living in the presentation config, a
 * screen cannot end up bilingual one control at a time.
 * @implements WID-086 — aspect chips use the shared display labels.
 *
 * @implements CON-125 — the «Uncovered» toggle shows the count of the coverage
 * report's uncovered set and narrows the map to those nodes.
 */
import { uiText } from "@/config/uiPresentation";
import { ASPECT_LABELS } from "@/styles/theme";

export interface GraphToolbarProps {
  availableAspects: string[];
  selectedAspects: Set<string>;
  onToggleAspect: (aspect: string) => void;

  availableRelTypes: string[];
  selectedRelTypes: Set<string>;
  onToggleRelType: (relType: string) => void;

  search: string;
  onSearchChange: (value: string) => void;

  onlyUnhealthy: boolean;
  onToggleOnlyUnhealthy: () => void;

  onlyUncovered: boolean;
  /** CON-125: size of the coverage report's uncovered set in scope. */
  uncoveredCount: number;
  onToggleOnlyUncovered: () => void;

  hasSelection: boolean;
  neighborhoodDepth: number | null;
  onNeighborhoodDepthChange: (depth: number | null) => void;

  onFit: () => void;

  nodeCount: number;
  edgeCount: number;

  className?: string;
}

const NEIGHBORHOOD_OPTIONS = [1, 2, 3];

export function GraphToolbar({
  availableAspects,
  selectedAspects,
  onToggleAspect,
  availableRelTypes,
  selectedRelTypes,
  onToggleRelType,
  search,
  onSearchChange,
  onlyUnhealthy,
  onToggleOnlyUnhealthy,
  onlyUncovered,
  uncoveredCount,
  onToggleOnlyUncovered,
  hasSelection,
  neighborhoodDepth,
  onNeighborhoodDepthChange,
  onFit,
  nodeCount,
  edgeCount,
  className,
}: GraphToolbarProps) {
  return (
    <div className={`graph-toolbar ${className || ""}`} data-spec-id="WID-086">
      <div className="graph-toolbar-row">
        <span className="graph-toolbar-label">{uiText("graphAspects")}</span>
        <div className="aspect-chips graph-toolbar-chips">
          {availableAspects.map((a) => (
            <button
              key={a}
              className={`chip chip-type ${selectedAspects.has(a) ? "active" : ""}`}
              onClick={() => onToggleAspect(a)}
              data-tip={uiText("graphAspectTip")}
            >
              {ASPECT_LABELS[a] ?? a.replace(/_/g, " ")}
            </button>
          ))}
        </div>
      </div>

      <div className="graph-toolbar-row">
        <span className="graph-toolbar-label">{uiText("graphRelations")}</span>
        <div className="aspect-chips graph-toolbar-chips">
          {availableRelTypes.map((rt) => (
            <button
              key={rt}
              className={`chip chip-type ${selectedRelTypes.has(rt) ? "active" : ""}`}
              onClick={() => onToggleRelType(rt)}
              data-tip={uiText("graphRelationTip")}
            >
              {rt}
            </button>
          ))}
        </div>
      </div>

      <div className="graph-toolbar-row graph-toolbar-row--controls">
        <input
          className="graph-toolbar-search"
          placeholder={uiText("graphSearchPlaceholder")}
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
          data-tip={uiText("graphSearchTip")}
        />

        <button
          className={`toolbar-btn ${onlyUnhealthy ? "active" : ""}`}
          onClick={onToggleOnlyUnhealthy}
          data-tip={uiText("graphOnlyUnhealthyTip")}
        >
          {uiText("graphOnlyUnhealthy")}
        </button>

        <button
          className={`toolbar-btn ${onlyUncovered ? "active" : ""}`}
          onClick={onToggleOnlyUncovered}
          data-tip={uiText("graphOnlyUncoveredTip")}
        >
          {uiText("graphOnlyUncovered")} {uncoveredCount}
        </button>

        <label className="graph-toolbar-neighborhood" data-tip={uiText("graphNeighborhoodTip")}>
          <span>{uiText("graphNeighborhood")}</span>
          <select
            disabled={!hasSelection}
            value={neighborhoodDepth ?? ""}
            onChange={(e) => {
              const v = e.target.value;
              onNeighborhoodDepthChange(v === "" ? null : Number(v));
            }}
          >
            <option value="">{uiText("graphNeighborhoodOff")}</option>
            {NEIGHBORHOOD_OPTIONS.map((d) => (
              <option key={d} value={d}>
                {uiText("graphNeighborhoodHops", { hops: d })}
              </option>
            ))}
          </select>
        </label>

        <button className="toolbar-btn" onClick={onFit} data-tip={uiText("graphFitTip")}>
          {uiText("graphFit")}
        </button>

        <div className="graph-toolbar-spacer" />

        <span className="graph-toolbar-counts">
          {uiText("graphCounts", { nodes: nodeCount, edges: edgeCount })}
        </span>
      </div>
    </div>
  );
}
