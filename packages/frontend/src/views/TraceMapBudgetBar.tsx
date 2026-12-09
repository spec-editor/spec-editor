"use client";

/**
 * TraceMapBudgetBar — the Trace map's start-budget controls: how many of the
 * graph's nodes are on screen, which rung of the expansion ladder produced
 * them, and the two buttons that move along it.
 *
 * @implements WID-077 — shown/total node counter next to the map, and
 * expansion (neighbours → whole aspect → whole graph) as an explicit user
 * action that is reversible: "Collapse" walks the same ladder back. Labels
 * and ladder come from `config/ui-presentation.json`, so the wording and the
 * offered steps are a presentation decision, not markup here.
 */
import { uiText } from "@/config/uiPresentation";
import { stepScope, type TraceMapScope } from "@/graph/startBudget";

export interface TraceMapBudgetBarProps {
  scope: TraceMapScope;
  hasSelection: boolean;
  /** Nodes currently rendered. */
  shown: number;
  /** Nodes the graph has in total, before the budget narrowed it. */
  total: number;
  onScopeChange: (scope: TraceMapScope) => void;
  className?: string;
}

function scopeLabel(scope: TraceMapScope, hasSelection: boolean): string {
  if (scope === "start") {
    return uiText(hasSelection ? "traceMapScopeStartSelected" : "traceMapScopeStartSlice");
  }
  if (scope === "neighbours") return uiText("traceMapScopeNeighbours");
  if (scope === "aspect") return uiText("traceMapScopeAspect");
  return uiText("traceMapScopeGraph");
}

export function TraceMapBudgetBar({
  scope,
  hasSelection,
  shown,
  total,
  onScopeChange,
  className,
}: TraceMapBudgetBarProps) {
  const wider = stepScope(scope, 1, hasSelection);
  const narrower = stepScope(scope, -1, hasSelection);

  return (
    <div
      className={`trace-map-budget ${className || ""}`}
      data-spec-id="WID-077"
      data-testid="trace-map-budget"
    >
      <span className="trace-map-budget-counter" data-testid="trace-map-budget-counter">
        {uiText("traceMapCounter", { shown, total })}
      </span>
      <span className="trace-map-budget-scope">
        {uiText("traceMapScopeCurrent", { scope: scopeLabel(scope, hasSelection) })}
      </span>
      {wider && (
        <button className="toolbar-btn" onClick={() => onScopeChange(wider)}>
          {uiText("traceMapExpand", { scope: scopeLabel(wider, hasSelection) })}
        </button>
      )}
      {narrower && (
        <button className="toolbar-btn" onClick={() => onScopeChange(narrower)}>
          {uiText("traceMapCollapse", { scope: scopeLabel(narrower, hasSelection) })}
        </button>
      )}
    </div>
  );
}
