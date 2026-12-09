"use client";

/**
 * @implements WID-076
 * @implements COM-062
 * @implements WID-140
 *
 * Status block of the Agents inspector (SCR-014). Takes the live
 * `AgentSessionState` (ENT-012, from `useAgentSessionState`) and renders the
 * indicator, active model, busy counter and limit all from that one record,
 * so they update together on every new journal record.
 */
import type { AgentSessionState, LadderStep } from "@/domain/agent-session-state";
import { deriveAgentInspectorStatus, type InspectorField } from "@/domain/agent-inspector-status";
import { AgentSessionBadge } from "./AgentSessionBadge";
import { uiText } from "@/config/uiPresentation";
import { useModelFormatter, type ModelFormatter } from "@/views/timeline/modelFormatter";

function stepText(s: LadderStep, formatModel: ModelFormatter): string {
  return `${formatModel(s.model)} / ${s.effort}, ${uiText("inspectorAttempt", { attempt: String(s.attempt) })}`;
}

function Field<T>({ label, field, format }: { label: string; field: InspectorField<T>; format: (v: T) => string }) {
  return (
    <div className="agent-inspector-field" data-known={field.known ? "true" : "false"}>
      <span className="agent-inspector-field-label">{label}</span>{" "}
      {field.known ? (
        <span className="agent-inspector-field-value">{format(field.value)}</span>
      ) : (
        <span className="agent-inspector-field-value" title={field.reason}>
          {uiText("inspectorNoData", { reason: field.reason })}
        </span>
      )}
    </div>
  );
}

export function AgentInspectorStatus({ record }: { record: AgentSessionState }) {
  const formatModel = useModelFormatter();
  const status = deriveAgentInspectorStatus(record);
  return (
    <div className="agent-inspector-status" data-spec-id="WID-076" data-testid="agent-inspector-status">
      <AgentSessionBadge state={{ ...record, state: status.state, notResponding: status.notResponding }} />
      <Field label={uiText("inspectorModel")} field={status.activeModel} format={formatModel} />
      <Field label={uiText("inspectorBusy")} field={status.busyCount} format={(v) => String(v)} />
      <Field label={uiText("inspectorLimit")} field={status.limit} format={(v) => `${v.used}/${v.max}`} />
      {status.solvedStep && (
        <div className="agent-inspector-field" data-testid="agent-inspector-solved-step">
          <span className="agent-inspector-field-label">{uiText("inspectorSolvedStep")}</span>{" "}
          <span className="agent-inspector-field-value">{stepText(status.solvedStep, formatModel)}</span>
        </div>
      )}
      {status.failedSteps.length > 0 && (
        <div className="agent-inspector-field" data-testid="agent-inspector-failed-steps">
          <span className="agent-inspector-field-label">{uiText("inspectorFailedSteps")}</span>
          <ul>
            {status.failedSteps.map((s) => (
              <li key={s.attempt}>
                {stepText(s, formatModel)}: {s.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
