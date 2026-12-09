"use client";

/**
 * views/inbox/ToolUsagePanel.tsx — the Ops section's read-only tool-usage block
 * from `tool_usage`: per window, calls per role × tool with p50/p95 latency and
 * the read-vs-write share, each role's tokens and $ beside its calls (coders and
 * the tester are rows like any other role), the top elements read and, per task,
 * calls and model reads next to the task's tokens and $. No control changes data.
 *
 * @implements COM-1049
 */
import { useMemo } from "react";
import { ErrorBanner } from "@/components/ui";
import { unavailable, pct, rows, text, useTool } from "@/components/AppBar/pipelineData";

const WINDOW_MS = 7 * 24 * 3600 * 1000;
const ms = (v: unknown) => (typeof v === "number" ? `${Math.round(v)} ms` : "—");
const usd = (v: unknown) => (typeof v === "number" ? `$${v.toFixed(2)}` : "—");

/** @implements REQ-188 — no heading for a section without content. */
export function ToolUsagePanel() {
  const since = useMemo(() => new Date(Date.now() - WINDOW_MS).toISOString(), []);
  const usage = useTool("tool_usage", { since });
  const d = usage.state === "ok" ? usage.data : {};
  const roles = rows(d.roles);
  const tools = rows(d.tools);
  const tasks = rows(d.tasks);
  const top = rows(d.top_elements);
  const empty = roles.length === 0 && tools.length === 0 && tasks.length === 0;
  return (
    <div className="tool-usage-panel" data-testid="tool-usage-panel" data-spec-id="WID-152">
      <h4>Tool usage (7 days)</h4>
      {usage.state === "loading" && <div aria-busy="true">Loading tool usage…</div>}
      {usage.state === "error" && <ErrorBanner message={unavailable("Tool usage", usage)} />}
      {usage.state === "ok" && (empty ? <div data-testid="tool-usage-empty">No data.</div> : (
        <>
          <table data-testid="tool-usage-roles">
            <thead><tr><th>Role</th><th>Calls</th><th>Tokens</th><th>$</th><th>p50</th><th>p95</th><th>Read</th><th>Write</th></tr></thead>
            <tbody>
              {roles.map((r) => (
                <tr key={text(r.role)} data-testid="tool-usage-role-row">
                  <td>{text(r.role)}</td><td>{text(r.calls)}</td><td>{text(r.tokens)}</td><td>{usd(r.cost_usd)}</td>
                  <td>{ms(r.p50_ms)}</td><td>{ms(r.p95_ms)}</td><td>{pct(r.read_share)}</td><td>{pct(r.write_share)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <table data-testid="tool-usage-tools">
            <thead><tr><th>Role</th><th>Tool</th><th>Calls</th><th>p50</th><th>p95</th><th>Read</th><th>Write</th></tr></thead>
            <tbody>
              {tools.map((t) => (
                <tr key={`${text(t.role)}/${text(t.tool)}`} data-testid="tool-usage-tool-row">
                  <td>{text(t.role)}</td><td>{text(t.tool)}</td><td>{text(t.calls)}</td>
                  <td>{ms(t.p50_ms)}</td><td>{ms(t.p95_ms)}</td><td>{pct(t.read_share)}</td><td>{pct(t.write_share)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {top.length > 0 && (
            <>
              <h5>Top elements read</h5>
              <ul data-testid="tool-usage-top">
                {top.map((e) => <li key={text(e.element)}>{text(e.element)} — {text(e.reads)}</li>)}
              </ul>
            </>
          )}
          <table data-testid="tool-usage-tasks">
            <thead><tr><th>Task</th><th>Calls</th><th>Model reads</th><th>Tokens</th><th>$</th></tr></thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={text(t.task_id)} data-testid="tool-usage-task-row">
                  <td>{text(t.task_id)}</td><td>{text(t.calls)}</td><td>{text(t.reads)}</td><td>{text(t.tokens)}</td><td>{usd(t.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ))}
    </div>
  );
}
