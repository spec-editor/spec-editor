/**
 * Trace filters shared by the Trace report and the Trace graph: the relation
 * type and the uncovered-only switch survive switching between the two views
 * (kept in sessionStorage). No React.
 *
 * @implements WID-116
 */
export interface SharedTraceFilters {
  relType?: string;
  onlyUncovered?: boolean;
}

const KEY = "trace-shared-filters";

export function readSharedFilters(): SharedTraceFilters {
  if (typeof window === "undefined") return {};
  try {
    const v = JSON.parse(window.sessionStorage.getItem(KEY) ?? "{}") as SharedTraceFilters;
    return {
      relType: typeof v.relType === "string" ? v.relType : undefined,
      onlyUncovered: v.onlyUncovered === true ? true : undefined,
    };
  } catch {
    return {};
  }
}

export function writeSharedFilters(patch: SharedTraceFilters): void {
  if (typeof window === "undefined") return;
  const next = { ...readSharedFilters(), ...patch };
  window.sessionStorage.setItem(KEY, JSON.stringify(next));
}
