/** @implements REQ-099 — a screen calls each tool at most once at load. */
import { describe, expect, it, vi } from "vitest";
import { sharedToolRead } from "../pipelineData";

describe("sharedToolRead (REQ-099)", () => {
  it("two readers of one tool at load make one call; a later read calls again", async () => {
    const callToolJson = vi.fn().mockResolvedValue({ records: [] });
    const mcp = { callToolJson } as never;
    await Promise.all([sharedToolRead(mcp, "pool_records_get"), sharedToolRead(mcp, "pool_records_get")]);
    expect(callToolJson).toHaveBeenCalledTimes(1);
    await sharedToolRead(mcp, "pool_records_get");
    expect(callToolJson).toHaveBeenCalledTimes(2);
  });

  it("a reader mounting after the answer reuses a recent one; a plain re-read calls again", async () => {
    const callToolJson = vi.fn().mockResolvedValue({ engine_running: true });
    const mcp = { callToolJson } as never;
    await sharedToolRead(mcp, "pipeline_status", {}, 10_000);
    expect(await sharedToolRead(mcp, "pipeline_status", {}, 10_000)).toEqual({ engine_running: true });
    expect(callToolJson).toHaveBeenCalledTimes(1);
    await sharedToolRead(mcp, "pipeline_status");
    expect(callToolJson).toHaveBeenCalledTimes(2);
  });
});
