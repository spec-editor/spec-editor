/**
 * views/board/deliveryActions.ts — manual delivery actions of the Delivery tab:
 * the confirmation text and the MCP call of re-analyze, re-plan and run the
 * engine now. The calls are the ones the delivery inspector and the Ops board
 * controls send (spec_editor_system manager_action / engine_step); no new tool.
 *
 * @implements CON-050
 */
export type DeliveryAction =
  | { kind: "reanalyze"; sourceId: string }
  | { kind: "replan"; elementId: string }
  | { kind: "engine" };

export interface DeliveryActionCall {
  tool: "spec_editor_system";
  args: Record<string, unknown>;
}

/** Confirmation text: names the action and its target. */
export function confirmText(a: DeliveryAction): string {
  switch (a.kind) {
    case "reanalyze":
      return `Re-analyze source ${a.sourceId}?`;
    case "replan":
      return `Re-plan element ${a.elementId}?`;
    case "engine":
      return "Run the engine now?";
  }
}

export function actionCall(a: DeliveryAction): DeliveryActionCall {
  switch (a.kind) {
    case "reanalyze":
      return {
        tool: "spec_editor_system",
        args: { command: "manager_action", role: "analysis-coordinator", action: "analyze_source", payload: { source_id: a.sourceId } },
      };
    case "replan":
      return {
        tool: "spec_editor_system",
        args: { command: "manager_action", role: "delivery-coordinator", action: "intake", payload: { element_id: a.elementId } },
      };
    case "engine":
      return { tool: "spec_editor_system", args: { command: "engine_step" } };
  }
}

/** Key of the row/board the action started from (result is shown there). */
export function actionKey(a: DeliveryAction): string {
  return a.kind === "engine" ? "board" : a.kind === "reanalyze" ? a.sourceId : a.elementId;
}

interface Caller {
  callToolJson<T>(tool: string, args: Record<string, unknown>): Promise<T>;
}

/** Sends the call and returns the one-line result for the originating row. */
export async function sendAction(mcp: Caller, a: DeliveryAction): Promise<{ ok: boolean; text: string }> {
  const c = actionCall(a);
  try {
    const r = await mcp.callToolJson<{ status?: string; message?: string; task_id?: string; fired?: unknown[] }>(c.tool, c.args);
    if (r.status === "error") return { ok: false, text: r.message || "failed" };
    if (a.kind === "engine") return { ok: true, text: `Engine ran: ${r.fired?.length ?? 0} fired` };
    return { ok: true, text: r.task_id ? `Queued as task ${r.task_id}` : "Queued" };
  } catch (e: unknown) {
    return { ok: false, text: e instanceof Error ? e.message : "failed" };
  }
}
