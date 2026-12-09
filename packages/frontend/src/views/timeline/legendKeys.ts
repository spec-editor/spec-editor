/**
 * Which Timeline legend notations occur in what the Timeline renders now.
 *
 * @implements REQ-056 — the Timeline's legend explains only the notations its
 * visible marks use and recomputes whenever the window/filter changes the mark
 * set. Keys match `config/ui-presentation.json`'s `timeline` legend entries.
 * @implements SCR-010 — only agent runs are drawn: no deployment, incident or
 * "No time" entry.
 */
import { agentRunLegendKey } from "./capsuleColors";

export interface TimelineLegendInput {
  agentRuns?: readonly { outcome: string }[];
  /** Marks standing for several elements at once (a label cluster). */
  clusterCount?: number;
}

export function timelineLegendKeys({ agentRuns, clusterCount = 0 }: TimelineLegendInput): Set<string> {
  const keys = new Set<string>();
  for (const run of agentRuns ?? []) keys.add(agentRunLegendKey(run.outcome));
  if (clusterCount > 0) keys.add("cluster");
  return keys;
}
