"use client";

/**
 * @implements WID-073
 * @implements COM-014 — replay rows use the shared report style set.
 *
 * Separate "Coder replay" group of the Runs screen. Rows come from
 * `mapReplayRunRows`; cost is shown as received (unknown → uiText("noData"), never 0).
 */

import type { ReplayRunRow } from "./replayRunRows";
import { uiText } from "@/config/uiPresentation";

export interface ReplayRunsGroupProps {
  rows: readonly ReplayRunRow[];
  /** Opens the journal events filtered to the given run. */
  onOpenJournal: (journalRunId: string) => void;
}

function fmtCost(v: number | null): string {
  return v === null ? uiText("noData") : `$${v.toFixed(4)}`;
}

function fmtTime(v: string | null): string {
  return v ?? "—";
}

export function ReplayRunsGroup({ rows, onOpenJournal }: ReplayRunsGroupProps) {
  return (
    <section data-spec-id="WID-073" aria-label="Coder replay runs">
      <h3 className="report-section-title">Coder replay</h3>
      {rows.length === 0 ? (
        <p className="report-empty" data-testid="replay-runs-empty">No coder replay runs yet.</p>
      ) : (
        <table className="report-table">
          <thead>
            <tr>
              <th>Candidate</th>
              <th>Benchmark set</th>
              <th>Tasks</th>
              <th>Source</th>
              <th>Verdict</th>
              <th>Cost (USD)</th>
              <th>Started</th>
              <th>Finished</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.runId} data-testid="replay-run-row">
                <td>{r.candidateId}</td>
                <td>{r.benchmarkSetId}</td>
                <td>{r.taskCount}</td>
                <td>{r.launchSource}</td>
                <td>{r.verdict}</td>
                <td>{fmtCost(r.costUsd)}</td>
                <td>{fmtTime(r.startedAt)}</td>
                <td>{fmtTime(r.finishedAt)}</td>
                <td>
                  <button type="button" className="report-button" onClick={() => onOpenJournal(r.journalRunId)}>
                    Journal events
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
