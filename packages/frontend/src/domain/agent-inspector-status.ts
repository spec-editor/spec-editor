/**
 * @implements WID-076
 * @implements COM-062
 *
 * Every status field of the Agents inspector (indicator, active model, busy
 * counter, limit) derived from ONE `AgentSessionState` record, so the fields
 * cannot contradict each other. A value the record does not carry is
 * `{ known: false, reason }` ("no data" + why), never a dash or a zero.
 */
import type { AgentSessionState, AgentSessionStateValue, FailedLadderStep, LadderStep } from "./agent-session-state";
import { uiText } from "@/config/uiPresentation";

export type InspectorField<T> = { known: true; value: T } | { known: false; reason: string };

export interface AgentInspectorStatus {
  /** Session state for the indicator; `stale` is never reported while work is unfinished. */
  state: AgentSessionStateValue;
  notResponding: boolean;
  activeModel: InspectorField<string>;
  busyCount: InspectorField<number>;
  limit: InspectorField<{ used: number; max: number }>;
  solvedStep?: LadderStep;
  failedSteps: FailedLadderStep[];
}

export function deriveAgentInspectorStatus(record: AgentSessionState): AgentInspectorStatus {
  const busy = record.busyCount;
  const hasWork = busy !== undefined && busy > 0;
  const stuckWithWork = record.state === "stale" && hasWork;
  return {
    state: stuckWithWork ? "active" : record.state,
    notResponding: stuckWithWork ? true : record.notResponding,
    activeModel: record.activeModel
      ? { known: true, value: record.activeModel }
      : { known: false, reason: uiText("inspectorReasonNoModel") },
    busyCount:
      busy !== undefined
        ? { known: true, value: busy }
        : { known: false, reason: uiText("inspectorReasonNoBusy") },
    limit:
      record.limit && record.limit.max > 0
        ? { known: true, value: record.limit }
        : { known: false, reason: uiText("inspectorReasonNoLimit") },
    solvedStep: record.solvedStep,
    failedSteps: record.failedSteps ?? [],
  };
}
