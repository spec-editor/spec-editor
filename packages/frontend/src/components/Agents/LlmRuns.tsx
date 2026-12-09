"use client";

/**
 * @implements WID-034
 * @implements WID-140
 *
 * LLM call runs of one agent (any role): the run list from `task_log`'s
 * `llm_runs` summary rows (via `spec_editor_system`), and the raw attempts
 * (`llm_attempts`) of the selected run.
 * No logs (or a failed fetch) is the empty state, never an error.
 */
import { useEffect, useState } from "react";
import { EmptyState } from "@/components/ui";
import { uiText } from "@/config/uiPresentation";
import { useOptionalMcp } from "@/mcp/McpContext";
import { useModelFormatter } from "@/views/timeline/modelFormatter";

export interface LlmRunSummary {
  role: string;
  agent?: string | null;
  run_id: string;
  task_id?: string | null;
  model?: string | null;
  ts?: string | null;
  attempt: number;
  attempts: number;
  validation_errors: boolean;
  cost: number | null;
}

export interface LlmAttempt {
  attempt?: number;
  prompt?: { system?: string; user?: string };
  response?: string;
  validation_errors?: unknown;
  usage?: unknown;
  cost?: number | null;
}

export interface LlmRunsClient {
  callToolJson<T = unknown>(tool: string, args: Record<string, unknown>): Promise<T>;
}

export function LlmRuns({ agent, client }: { agent: string; client?: LlmRunsClient }) {
  const formatModel = useModelFormatter();
  const mcp: LlmRunsClient | null = client ?? useOptionalMcp();
  const [runs, setRuns] = useState<LlmRunSummary[]>([]);
  const [selected, setSelected] = useState<LlmRunSummary | null>(null);
  const [attempts, setAttempts] = useState<LlmAttempt[]>([]);

  useEffect(() => {
    let live = true;
    setSelected(null);
    if (!mcp) {
      setRuns([]);
      return;
    }
    mcp
      .callToolJson<{ llm_runs?: LlmRunSummary[] }>("spec_editor_system", {
        command: "task_log",
        agent,
      })
      .then((r) => live && setRuns(r?.llm_runs ?? []))
      .catch(() => live && setRuns([]));
    return () => {
      live = false;
    };
  }, [mcp, agent]);

  useEffect(() => {
    setAttempts([]);
    if (!selected || !mcp) return;
    let live = true;
    mcp
      .callToolJson<{ llm_attempts?: LlmAttempt[] }>("spec_editor_system", {
        command: "task_log",
        agent,
        role: selected.role,
        run_id: selected.run_id,
      })
      .then((r) => live && setAttempts(r?.llm_attempts ?? []))
      .catch(() => live && setAttempts([]));
    return () => {
      live = false;
    };
  }, [mcp, agent, selected]);

  if (runs.length === 0) {
    return (
      <div data-spec-id="WID-034" data-testid="llm-runs-empty">
        <EmptyState message={uiText("llmRunsEmpty")} />
      </div>
    );
  }
  return (
    <div data-spec-id="WID-034" data-testid="llm-runs">
      <ul>
        {runs.map((run) => (
          <li key={`${run.role}/${run.run_id}`} data-testid="llm-run-row" data-run-id={run.run_id}>
            <button type="button" onClick={() => setSelected(run)}>
              {run.run_id} · {run.ts ?? "—"} · {formatModel(run.model) || "?"} · #{run.attempt}/
              {run.attempts} · {run.validation_errors ? "⚠" : "✓"} · {run.cost ?? "—"}
            </button>
          </li>
        ))}
      </ul>
      {selected &&
        attempts.map((a, i) => (
          <section key={i} data-testid="llm-attempt">
            <h4>{uiText("llmRunsSystem")}</h4>
            <pre>{a.prompt?.system}</pre>
            <h4>{uiText("llmRunsUser")}</h4>
            <pre>{a.prompt?.user}</pre>
            <h4>{uiText("llmRunsResponse")}</h4>
            <pre>{a.response}</pre>
            {Array.isArray(a.validation_errors) && a.validation_errors.length > 0 && (
              <>
                <h4>{uiText("llmRunsValidation")}</h4>
                <pre>{JSON.stringify(a.validation_errors, null, 2)}</pre>
              </>
            )}
            <pre>{JSON.stringify({ usage: a.usage ?? null, cost: a.cost ?? null })}</pre>
          </section>
        ))}
    </div>
  );
}
