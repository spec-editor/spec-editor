/**
 * @implements CON-175 — the chain from now to Done.
 * @implements CON-176 — BLOCKS with its reason and the blocker count.
 * @implements CON-177 — states only, no estimate.
 */
import { describe, expect, it } from "vitest";
import { buildFeatureRows } from "../featureRows";
import { featureOf, pathChain } from "../pathChain";

const row = (element: string, over: Record<string, unknown> = {}) => ({
  element, source: "SRC-1", plan: null, where_now: { state: "waiting" }, last_plan_event: null, next_step: null, question_id: null, ...over,
});

describe("PathChain", () => {
  it("blocker banner count and BLOCKS reason", () => {
    const rows = buildFeatureRows([
      { lane: "coding", rows: [row("A", { where_now: { state: "waiting", blocked_by: ["X", "Y"] } })] },
      { lane: "coding", rows: [row("X", { source: "SRC-2", where_now: { state: "running" } }), row("Y", { source: "SRC-2" })] },
    ] as never);
    const chain = pathChain(featureOf(rows, "A")!, rows);
    expect(chain.blockers).toBe(2);
    expect(chain.steps.map((s) => s.label).slice(-7)).toEqual(["Analysis", "Plan", "Coding", "Verify", "Tested", "Release", "Done"]);
    const coding = chain.steps.find((s) => s.key === "Coding")!;
    expect(coding.blocks).toBe("declared dependency");
    expect(coding.state).toBe("waiting");
    expect(chain.steps.find((s) => s.key === "Release")!.state).toBe("not_started");
    expect(chain.steps.find((s) => s.key === "Analysis")!.state).toBe("done");
  });
});
