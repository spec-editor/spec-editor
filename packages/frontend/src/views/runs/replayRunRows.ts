/**
 * @implements WID-073
 *
 * Maps CoderReplayRun records (ENT-010) and the replay cost article from
 * run_metrics into row data for the Runs view. The UI never recomputes
 * cost: `costUsd` is the run_metrics article for that run, else null — an unknown cost is never
 * coerced to 0. The launch source is taken from the CoderReplayRun record.
 */

export type ReplayVerdict =
  | "accepted"
  | "rejected"
  | "rejected_early"
  | "aborted_by_budget";

export type ReplayLaunchSource = "auto" | "operator";

export interface CoderReplayRun {
  run_id: string;
  candidate_ref: string;
  benchmark_set_id: string;
  task_refs?: string[];
  launch_source: ReplayLaunchSource;
  verdict: ReplayVerdict;
  started_at?: string | null;
  finished_at?: string | null;
}

/** Replay cost articles from run_metrics, keyed by run_id (USD). */
export type ReplayCostByRun = Record<string, number | null | undefined>;

export interface ReplayRunRow {
  kind: "replay";
  runId: string;
  candidateId: string;
  benchmarkSetId: string;
  taskCount: number;
  launchSource: ReplayLaunchSource;
  verdict: ReplayVerdict;
  costUsd: number | null;
  startedAt: string | null;
  finishedAt: string | null;
  /** Journal filter that opens this run's events. */
  journalRunId: string;
}

function knownCost(v: number | null | undefined): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function mapReplayRunRow(
  run: CoderReplayRun,
  costs: ReplayCostByRun = {},
): ReplayRunRow {
  return {
    kind: "replay",
    runId: run.run_id,
    candidateId: run.candidate_ref,
    benchmarkSetId: run.benchmark_set_id,
    taskCount: run.task_refs?.length ?? 0,
    launchSource: run.launch_source,
    verdict: run.verdict,
    costUsd: knownCost(costs[run.run_id]),
    startedAt: run.started_at ?? null,
    finishedAt: run.finished_at ?? null,
    journalRunId: run.run_id,
  };
}

/** An empty result is the explicit empty state of the replay group. */
export function mapReplayRunRows(
  runs: CoderReplayRun[],
  costs: ReplayCostByRun = {},
): ReplayRunRow[] {
  return runs.map((r) => mapReplayRunRow(r, costs));
}
