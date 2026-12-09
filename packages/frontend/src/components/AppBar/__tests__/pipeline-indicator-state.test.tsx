/**
 * @implements WID-091
 * @implements WID-102
 * @implements CON-151
 */
import { describe, expect, it } from "vitest";
import { derivePipeline, derivePipelineState, restartingTo } from "@/components/AppBar/pipelineData";

const ok = (data: Record<string, unknown>) => ({ state: "ok" as const, data });
const good = ok({ engine_running: true, roles: { coder: "working" }, pool_parked: false, roles_without_account: [], stand_stale: false });
const loading = { state: "loading" as const };

describe("derivePipelineState (pipeline_status)", () => {
  it("normal when everything works", () => expect(derivePipelineState(good, false)).toBe("normal"));
  it("pending, then nodata after timeout or error", () => {
    expect(derivePipelineState(loading, false)).toBe("pending");
    expect(derivePipelineState(loading, true)).toBe("nodata");
    expect(derivePipelineState({ state: "error", reason: "test" }, false)).toBe("nodata");
  });
  it("stopped when engine down, normal when the engine runs with idle roles", () => {
    expect(derivePipelineState(ok({ ...good.data, engine_running: false }), false)).toBe("stopped");
    expect(derivePipelineState(ok({ ...good.data, roles: { coder: "stopped" } }), false)).toBe("normal");
  });
  it("attention on parked account or stale stand; role without account is not attention (CON-151)", () => {
    expect(derivePipelineState(ok({ ...good.data, pool_parked: true }), false)).toBe("attention");
    expect(derivePipelineState(ok({ ...good.data, roles_without_account: ["coder"] }), false)).toBe("normal");
    expect(derivePipelineState(ok({ ...good.data, stand_stale: true }), false)).toBe("attention");
  });
  it("restarting to a revision wins over stopped; empty revision does not count", () => {
    expect(derivePipelineState(ok({ ...good.data, engine_running: false, restarting_to: "r42" }), false)).toBe("restarting");
    expect(restartingTo(ok({ restarting_to: "r42" }))).toBe("r42");
    expect(restartingTo(ok({ restarting_to: "" }))).toBeNull();
    expect(restartingTo(loading)).toBeNull();
    expect(derivePipelineState(ok({ ...good.data, restarting_to: "" }), false)).toBe("normal");
  });
});

describe("derivePipeline reason (shared by chip and Agents header, WID-092)", () => {
  it("gives the first attention reason and explains normal state", async () => {
    const { derivePipeline } = await import("@/components/AppBar/pipelineData");
    expect(derivePipeline(ok({ ...good.data, pool_parked: true }), false)).toEqual({ state: "attention", reason: "The account pool is parked. Free or add an account with `agents slots`." });
    expect(derivePipeline(ok({ ...good.data, roles_without_account: ["coder"] }), false).state).toBe("normal");
    expect(derivePipeline(good, false).reason).toContain("engine is running");
  });
});


describe("REQ-190 honest pipeline states", () => {
  it("retains the read error and distinguishes an incomplete answer from a stopped engine", () => {
    expect(derivePipeline({ state: "error", reason: "permission denied" }, false).reason).toContain("permission denied");
    expect(derivePipeline(ok({}), false).state).toBe("nodata");
  });
  it("explains paused roles, including partial pauses", () => {
    const paused = { ...good.data, roles: { coder: "stopped" }, paused_roles: { coder: "paused by operator since 2026-10-20" } };
    expect(derivePipeline(ok(paused), false)).toMatchObject({ state: "paused", reason: expect.stringContaining("paused by operator") });
    expect(derivePipeline(ok({ ...paused, roles: { coder: "stopped", tester: "working" } }), false).state).toBe("attention");
  });
});

describe("CON-151 owner action", () => {
  it("owner action: role configuration gaps without an owner action give state normal", () => {
    for (const gap of [{ roles_without_account: ["coder"] }, { roles_without_model: ["tester"] }, { roles_without_account: ["coder"], roles_without_model: ["coder"] }]) {
      expect(derivePipeline(ok({ ...good.data, ...gap }), false).state).toBe("normal");
    }
  });
  it("owner action: a state needing an owner action gives attention whose text names that action", () => {
    expect(derivePipeline(ok({ ...good.data, pool_parked: true }), false)).toMatchObject({ state: "attention", reason: expect.stringContaining("Free or add an account") });
    expect(derivePipeline(ok({ ...good.data, stand_stale: true }), false)).toMatchObject({ state: "attention", reason: expect.stringContaining("Redeploy the stand") });
    expect(derivePipeline(ok({ ...good.data, roles_without_heartbeat: [{ role: "coder", age_seconds: 900 }] }), false)).toMatchObject({ state: "attention", reason: expect.stringContaining("Restart the engine") });
  });
});
