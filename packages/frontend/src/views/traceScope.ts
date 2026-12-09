/** The shared scope of the Trace map and Report. @implements REQ-192, CON-158 */
import type { ElementSummary } from "@/graph/types";

export const TRACE_SCOPE_DESCRIPTION = "Trace scope: all sources included; archived elements included. Spec has its own filters.";

export function isTraceElement(el: ElementSummary): boolean {
  // Every element of the sources aspect is a source, whatever its id prefix (@implements CON-158).
  void el;
  return true;
}

// "parent" is deliberately excluded from the default — hierarchy edges add
// clutter without adding trace information, and the layered layout no
// longer relies on them to place nodes. Still toggleable in the Trace map
// toolbar since it's derived from `availableRelTypes`, not this default set.
/** Trace links of the Trace map and the Atlas Traces tile (@implements REQ-256). */
export const TRACE_REL_TYPES: ReadonlySet<string> = new Set<string>([
  "implements",
  "tested_by",
  "violates",
  "deployed_to",
  "resolves",
  "builds",
]);
