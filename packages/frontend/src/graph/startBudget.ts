/**
 * Pure "start budget" for a graph view: the limited set of nodes a map opens
 * with, plus the explicit, reversible ladder that widens it.
 *
 * @implements WID-077 — Trace map opens on the neighbourhood of the selected
 * element, or (nothing selected) on a default-size slice of the graph, and
 * widens only by an explicit user step: neighbours one hop further, the whole
 * aspect of the selected element, the whole graph. Every step is reversible
 * because the scope is a position on this ladder, not a destructive filter —
 * stepping back recomputes the narrower scope from the same full model. The
 * sizes/depths themselves come from `config/ui-presentation.json`
 * (`TRACE_MAP_BUDGET`), never from constants here.
 *
 * No React, no DOM — same contract as the other `graph/*` modules.
 */
import { applyFilters } from "./filters";
import type { GraphModel } from "./types";
import { TRACE_MAP_BUDGET, type TraceMapBudget } from "@/config/uiPresentation";

/** Position on the expansion ladder; `"start"` is the opening budget. */
export type TraceMapScope = "start" | "neighbours" | "aspect" | "graph";

/**
 * The ladder offered for the current selection state. Without a selection
 * there is no neighbourhood to widen and no element whose aspect to complete,
 * so the ladder is just "the default slice" → "everything".
 */
export function availableScopes(hasSelection: boolean): TraceMapScope[] {
  const steps = TRACE_MAP_BUDGET.expansionSteps;
  const ladder: TraceMapScope[] = ["start"];
  if (hasSelection && steps.includes("neighbours")) ladder.push("neighbours");
  if (hasSelection && steps.includes("aspect")) ladder.push("aspect");
  if (steps.includes("graph")) ladder.push("graph");
  return ladder;
}

/** Next/previous rung, or `null` at the end of the ladder. */
export function stepScope(
  scope: TraceMapScope,
  direction: 1 | -1,
  hasSelection: boolean,
): TraceMapScope | null {
  const ladder = availableScopes(hasSelection);
  const index = ladder.indexOf(scope);
  const next = ladder[(index < 0 ? 0 : index) + direction];
  return next ?? null;
}

/**
 * The default slice: the `defaultSliceSize` most connected nodes (ties broken
 * by id, so the slice is stable across reloads) and the edges between them.
 * Most connected first because a hub carries the most trace information per
 * node shown.
 */
function defaultSlice(model: GraphModel, size: number): GraphModel {
  if (model.nodes.length <= size) return model;
  const ranked = [...model.nodes].sort(
    (a, b) => b.degree - a.degree || a.id.localeCompare(b.id),
  );
  const keep = new Set(ranked.slice(0, size).map((n) => n.id));
  return {
    nodes: model.nodes.filter((n) => keep.has(n.id)),
    edges: model.edges.filter((e) => keep.has(e.source) && keep.has(e.target)),
    dangling: model.dangling.filter((d) => keep.has(d.source) || keep.has(d.target)),
  };
}

export interface StartBudgetOptions {
  scope: TraceMapScope;
  selectedId?: string | null;
  budget?: TraceMapBudget;
}

/**
 * Narrows `model` (already filter-applied) to the given rung of the ladder.
 * The caller keeps the full model, so widening and narrowing are both just a
 * different `scope` on the same input.
 */
export function applyStartBudget(
  model: GraphModel,
  { scope, selectedId, budget = TRACE_MAP_BUDGET }: StartBudgetOptions,
): GraphModel {
  const selected = selectedId
    ? model.nodes.find((n) => n.id === selectedId) ?? null
    : null;

  if (scope === "graph") return model;

  if (scope === "aspect") {
    if (!selected) return model;
    return applyFilters(model, { aspects: new Set([selected.aspect]) });
  }

  if (!selected) return defaultSlice(model, budget.defaultSliceSize);

  const depth =
    scope === "neighbours" ? budget.neighbourhoodDepth + 1 : budget.neighbourhoodDepth;
  return applyFilters(model, { neighborhoodOf: { id: selected.id, depth } });
}
