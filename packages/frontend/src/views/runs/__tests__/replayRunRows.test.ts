import { describe, expect, it } from "vitest";
import { mapReplayRunRow, mapReplayRunRows } from "../replayRunRows";

const run = {
  run_id: "r1",
  candidate_ref: "soul@c1",
  benchmark_set_id: "bs1",
  task_refs: ["t1", "t2"],
  launch_source: "operator" as const,
  verdict: "accepted" as const,
  started_at: "2026-09-25T10:00:00Z",
  finished_at: "2026-09-25T10:05:00Z",
};

describe("mapReplayRunRow", () => {
  it("maps fields and counts tasks", () => {
    const row = mapReplayRunRow(run, { r1: 1.5 });
    expect(row).toMatchObject({
      kind: "replay",
      candidateId: "soul@c1",
      benchmarkSetId: "bs1",
      taskCount: 2,
      launchSource: "operator",
      verdict: "accepted",
      costUsd: 1.5,
      journalRunId: "r1",
    });
  });
  it("takes the run_metrics cost", () => {
    expect(mapReplayRunRow(run, { r1: 0.7 }).costUsd).toBe(0.7);
  });
  it("keeps unknown cost null, not 0", () => {
    expect(mapReplayRunRow(run).costUsd).toBeNull();
    expect(mapReplayRunRow(run, { r1: null }).costUsd).toBeNull();
  });
  it("keeps a real 0 cost", () => {
    expect(mapReplayRunRow(run, { r1: 0 }).costUsd).toBe(0);
  });
  it("returns an empty list for no runs", () => {
    expect(mapReplayRunRows([])).toEqual([]);
  });
});
