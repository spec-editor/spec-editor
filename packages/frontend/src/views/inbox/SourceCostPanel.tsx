"use client";

/**
 * views/inbox/SourceCostPanel.tsx — the Ops section's per-source cost list,
 * rendered off the read-only `source_cost_get` MCP tool (COM-420). It shows
 * exactly the server's account in the server's order (spent $, descending):
 * spent $, failures, waiting tasks and the exceeded / withdrawn marks. A
 * source with no attempts is shown with real zeros; when the server returns
 * no accounts at all, an explicit no-data notice is shown instead of an
 * empty screen. Nothing is summed, sorted or recomputed here.
 *
 * Reads the same way the Agents panel does (`useTool`): one finite
 * loading / error / ok state.
 *
 * @implements COM-420
 * @implements COM-926
 * @implements REQ-190
 */
import { unavailable, useTool } from "@/components/AppBar/pipelineData";
import { LoadingState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";

interface SourceCostRow {
  source_id: string;
  spent_usd: number;
  failures: number;
  waiting: number;
  exceeded: boolean;
  withdrawn: boolean;
}

interface SourceCostPayload {
  sources: SourceCostRow[];
}

export function SourceCostPanel() {
  const block = useTool("source_cost_get");
  const rows = block.state === "ok" ? ((block.data as unknown as Partial<SourceCostPayload>).sources ?? []) : null;

  return (
    <div className="source-cost-panel" data-spec-id="WID-151" data-testid="source-cost-panel">
      <h4>{uiText("costTitle")}</h4>
      {block.state === "loading" && <LoadingState message={uiText("costLoading")} source="source_cost_get" />}
      {block.state === "error" && <div role="alert" data-testid="source-cost-error">{unavailable("Costs by source", block)}</div>}
      {rows && rows.length === 0 && (
        <div className="source-cost-empty" data-testid="source-cost-empty">
          {uiText("costEmpty")}
        </div>
      )}
      {rows && rows.length > 0 && (
        <table data-testid="source-cost-table">
          <thead>
            <tr>
              <th>{uiText("costColSource")}</th>
              <th>{uiText("costColSpent")}</th>
              <th>{uiText("costColFailures")}</th>
              <th>{uiText("costColPending")}</th>
              <th>{uiText("costColMarks")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.source_id} data-testid="source-cost-row">
                <td>{r.source_id}</td>
                <td>{r.spent_usd.toFixed(2)}</td>
                <td>{r.failures}</td>
                <td>{r.waiting}</td>
                <td>
                  {r.exceeded && <span data-testid="source-cost-exceeded">{uiText("costExceeded")}</span>}
                  {r.exceeded && r.withdrawn && " · "}
                  {r.withdrawn && <span data-testid="source-cost-withdrawn">{uiText("costWithdrawn")}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
