"use client";

/**
 * GraphToolbar — filter controls for a graph view: aspect/relType toggle
 * chips, search, "only unhealthy" / "only holes", neighborhood depth for the
 * selected node, a "fit" button, and node/edge counts.
 */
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

  onlyHoles: boolean;
  onToggleOnlyHoles: () => void;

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
  onlyHoles,
  onToggleOnlyHoles,
  hasSelection,
  neighborhoodDepth,
  onNeighborhoodDepthChange,
  onFit,
  nodeCount,
  edgeCount,
  className,
}: GraphToolbarProps) {
  return (
    <div className={`graph-toolbar ${className || ""}`}>
      <div className="graph-toolbar-row">
        <span className="graph-toolbar-label">Aspects</span>
        <div className="aspect-chips graph-toolbar-chips">
          {availableAspects.map((a) => (
            <button
              key={a}
              className={`chip chip-type ${selectedAspects.has(a) ? "active" : ""}`}
              onClick={() => onToggleAspect(a)}
              data-tip="Toggle whether elements of this aspect appear on the graph."
            >
              {a.replace(/_/g, " ")}
            </button>
          ))}
        </div>
      </div>

      <div className="graph-toolbar-row">
        <span className="graph-toolbar-label">Relations</span>
        <div className="aspect-chips graph-toolbar-chips">
          {availableRelTypes.map((rt) => (
            <button
              key={rt}
              className={`chip chip-type ${selectedRelTypes.has(rt) ? "active" : ""}`}
              onClick={() => onToggleRelType(rt)}
              data-tip="Toggle whether relationships of this type appear on the graph."
            >
              {rt}
            </button>
          ))}
        </div>
      </div>

      <div className="graph-toolbar-row graph-toolbar-row--controls">
        <input
          className="graph-toolbar-search"
          placeholder="Search id or title..."
          value={search}
          onChange={(e) => onSearchChange(e.target.value)}
          data-tip="Filter the graph to nodes whose id or title matches this text."
        />

        <button
          className={`toolbar-btn ${onlyUnhealthy ? "active" : ""}`}
          onClick={onToggleOnlyUnhealthy}
          data-tip="Toggle showing only nodes whose health is not ok."
        >
          Only unhealthy
        </button>

        <button
          className={`toolbar-btn ${onlyHoles ? "active" : ""}`}
          onClick={onToggleOnlyHoles}
          data-tip="Toggle showing only coverage holes."
        >
          Only holes
        </button>

        <label className="graph-toolbar-neighborhood" data-tip="Limit the graph to nodes within N hops of the selected node.">
          <span>Neighborhood</span>
          <select
            disabled={!hasSelection}
            value={neighborhoodDepth ?? ""}
            onChange={(e) => {
              const v = e.target.value;
              onNeighborhoodDepthChange(v === "" ? null : Number(v));
            }}
          >
            <option value="">Off</option>
            {NEIGHBORHOOD_OPTIONS.map((d) => (
              <option key={d} value={d}>
                {d} hop{d > 1 ? "s" : ""}
              </option>
            ))}
          </select>
        </label>

        <button className="toolbar-btn" onClick={onFit} data-tip="Scale the graph so every node is visible.">
          ⤢ Fit
        </button>

        <div className="graph-toolbar-spacer" />

        <span className="graph-toolbar-counts">
          {nodeCount} node{nodeCount !== 1 ? "s" : ""} · {edgeCount} edge
          {edgeCount !== 1 ? "s" : ""}
        </span>
      </div>
    </div>
  );
}
