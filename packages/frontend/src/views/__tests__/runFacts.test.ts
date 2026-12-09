/** @implements CON-039 @implements REQ-239 @implements REQ-099 */
import { describe, expect, it, vi } from "vitest";
import { hasRunSign, loadRunFacts, ALL_RUN_SIGNS } from "../runFacts";

describe("run facts journal read", () => {
  it("reads the observation window in one bounded journal_query", async () => {
    const events = [
      ...Array.from({ length: 200 }, (_, i) => ({ seq: i + 1, kind: "element/changed", elements: ["MOD-1"] })),
      { seq: 203, kind: "element/changed", elements: ["CM-REQ-00"] },
      { seq: 204, kind: "task/verify", env: "HOST-test", elements: ["MOD-1"], payload: { verdict: "pass" } },
    ];
    const callToolJson = vi.fn().mockResolvedValue({ events, truncated: true, last_seq: 9000 });

    const facts = await loadRunFacts({ callToolJson }, "24h");

    expect(facts.get("MOD-1")).toEqual({ events: 200, acceptedLive: true });
    expect(hasRunSign(facts.get("CM-REQ-00"), ALL_RUN_SIGNS)).toBe(true);
    expect(callToolJson).toHaveBeenCalledTimes(1);
    const args = callToolJson.mock.calls[0][1];
    expect(args).toMatchObject({ order: "asc", limit: 400, fields: "summary" });
    expect(args).not.toHaveProperty("min_seq");
    expect(new Date(args.until_ts).getTime() - new Date(args.since_ts).getTime()).toBe(24 * 3600_000);
  });

  it("finishes an empty observation window in one query", async () => {
    const callToolJson = vi.fn().mockResolvedValue({ events: [], truncated: false });
    expect(await loadRunFacts({ callToolJson }, "7d")).toEqual(new Map());
    expect(callToolJson).toHaveBeenCalledTimes(1);
  });

  it("propagates a failed read instead of publishing incomplete coverage", async () => {
    const callToolJson = vi.fn().mockRejectedValueOnce(new Error("journal unavailable"));
    await expect(loadRunFacts({ callToolJson }, "24h")).rejects.toThrow("journal unavailable");
  });

  it("drops the answer when the view is closed or its observation window changes", async () => {
    const controller = new AbortController();
    const callToolJson = vi.fn().mockImplementationOnce(async () => {
      controller.abort(new Error("view closed"));
      return { events: [{ seq: 1, kind: "element/changed", elements: ["MOD-1"] }], truncated: true };
    });
    await expect(loadRunFacts({ callToolJson }, "24h", controller.signal)).rejects.toThrow("view closed");
    expect(callToolJson).toHaveBeenCalledTimes(1);
    expect(callToolJson.mock.calls[0][2]).toEqual({ signal: controller.signal });
  });
});
