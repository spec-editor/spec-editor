import { describe, expect, it } from "vitest";
import { buildLifecycleModel, type LifecycleStage } from "../lifecycleModel";

const ev = (n: number, kind: string, payload: Record<string, unknown> = {}, stage: LifecycleStage | null = null) => ({
  seq: n,
  ts: `2026-10-05T10:00:0${n}.000Z`,
  kind,
  payload,
  role: typeof payload.role === "string" ? payload.role : null,
  stage,
});

describe("lifecycle strip", () => {
  it("lifecycle strip: empty case is five not-reached stages", () => {
    const m = buildLifecycleModel([]);
    expect(m.stages.map((s) => s.state)).toEqual(Array(5).fill("not-reached"));
    expect(m.gates).toEqual([]);
  });

  it("lifecycle strip: stage states, attempts, gates and stacked repeats", () => {
    const m = buildLifecycleModel([
      ev(1, "delivery/analysis-applied", {}, "analysis"),
      ev(2, "delivery/plan-closed", { status: "done" }, "plan"),
      ev(3, "gate/decision", { gate: "plan", decision: "approved", by: "human:a", created_at: "2026-10-05T10:00:03.000Z" }),
      ev(4, "task/failed", { role: "coding" }, "code"),
      ev(5, "task/merge", { role: "coding" }, "code"),
      ev(6, "task/verify", { role: "tester", verdict: "pass" }, "verify"),
      ev(7, "gate/decision", { gate: "release", decision: "approved", by: "auto" }),
      ev(8, "delivery/release-applied", { role: "devops" }, "release"),
    ]);
    expect(m.stages.map((s) => s.state)).toEqual(["done", "done", "done", "done", "done"]);
    const code = m.stages[2];
    expect(code.attempts).toBe(2);
    expect(code.repeats.map((r) => r.attempt)).toEqual([2, 1]);
    expect(m.gates[0]).toMatchObject({ after: "plan", verdict: "approved", by: "human:a" });
  });

  it("lifecycle strip: a later gate decision supersedes the earlier one at the same boundary", () => {
    const m = buildLifecycleModel([
      ev(1, "gate/decision", { gate: "plan", decision: "approved", by: "consensus:blindvote" }),
      ev(2, "gate/decision", { gate: "plan", decision: "pending", by: "agent:project-mgr" }),
    ]);
    expect(m.gates).toHaveLength(1);
    expect(m.gates[0]).toMatchObject({ after: "plan", verdict: "pending", by: "agent:project-mgr" });
  });

  it("COM-1462: an event counts only toward the stage the backend put on it, whatever its role or kind", () => {
    const m = buildLifecycleModel([
      ev(1, "task/done", { task_id: "analyze-source:SRC-196", role: "analysis-coordinator", skipped: true }),
      ev(2, "task/verify", { task_id: "PLAN-1::fake-verify", role: "tester", verdict: "pass" }),
      ev(3, "delivery/deploy-applied", { role: "devops" }),
      ev(4, "task/done", { task_id: "T1", role: "coding" }, "code"),
      ev(5, "task/verify", { task_id: "verify-1", verdict: "passed" }, "verify"),
      ev(6, "task/done", { task_id: "deploy-test" }, "release"),
    ]);
    expect(m.stages.map((s) => s.state)).toEqual(["not-reached", "not-reached", "done", "done", "done"]);
    expect(m.stages[2].events.map((e) => e.payload?.task_id)).toEqual(["T1"]);
    expect(m.stages[3].events.map((e) => e.payload?.task_id)).toEqual(["verify-1"]);
    expect(m.stages[4].events.map((e) => e.payload?.task_id)).toEqual(["deploy-test"]);
  });
});
