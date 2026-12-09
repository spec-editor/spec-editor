import { spawnSync } from "node:child_process";
import { afterEach, describe, expect, it, vi } from "vitest";
import { checkSample, sampleProcess, watchStand } from "./stand-watchdog.js";
import { pythonBin } from "./stand.js";

vi.mock("node:child_process", () => ({ spawnSync: vi.fn() }));

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.resetAllMocks();
});

/** @implements REQ-226 */
describe("stand watchdog", () => {
  const limits = { threads: 300, cpu: 400 };

  it("passes a sample within both limits", () => {
    expect(checkSample("worker-0", { threads: 120, cpu: 40 }, limits)).toBeNull();
  });

  it("names the stand, the measured value and the limit on too many threads", () => {
    const msg = checkSample("worker-1", { threads: 1500, cpu: 10 }, limits);
    expect(msg).toContain("worker-1");
    expect(msg).toContain("1500");
    expect(msg).toContain("300");
  });

  /** @implements REQ-225 */
  it("fails at exactly 300 threads because every sample must be below 300", () => {
    expect(checkSample("worker-0", { threads: 300, cpu: 0 }, limits)).toContain("must stay below 300");
    expect(checkSample("worker-0", { threads: 299, cpu: 0 }, limits)).toBeNull();
  });

  it("names the stand, the measured value and the limit on too much CPU", () => {
    const msg = checkSample("worker-2", { threads: 10, cpu: 950 }, limits);
    expect(msg).toContain("worker-2");
    expect(msg).toContain("950");
    expect(msg).toContain("400");
  });

  it("reports a breach once and stops sampling", () => {
    vi.useFakeTimers();
    const onBreach = vi.fn();
    watchStand("worker-0", 1, onBreach, 5000, () => ({ threads: 999, cpu: 0 }));
    vi.advanceTimersByTime(20_000);
    vi.useRealTimers();
    expect(onBreach).toHaveBeenCalledTimes(1);
  });

  /** @implements REQ-225 */
  it("samples immediately and every five seconds until stopped", () => {
    vi.useFakeTimers();
    const sample = vi.fn(() => ({ threads: 40, cpu: 0 }));
    const onSample = vi.fn();
    const onBreach = vi.fn();
    const stop = watchStand("worker-0", 1, onBreach, 5000, sample, onSample);
    expect(onSample).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(10_000);
    expect(onSample).toHaveBeenCalledTimes(3);
    stop();
    vi.advanceTimersByTime(10_000);
    expect(sample).toHaveBeenCalledTimes(3);
    expect(onBreach).not.toHaveBeenCalled();
  });

  it.each([null, { threads: 0, cpu: 0 }, { threads: NaN, cpu: 0 }, { threads: 40, cpu: NaN }])(
    "fails when a process sample is missing or invalid: %s",
    (value) => {
      vi.useFakeTimers();
      const onBreach = vi.fn();
      const sample = vi.fn(() => value);
      watchStand("worker-0", 1, onBreach, 5000, sample);
      vi.advanceTimersByTime(10_000);
      expect(onBreach).toHaveBeenCalledTimes(1);
      expect(onBreach.mock.calls[0][0]).toContain("worker-0");
      expect(sample).toHaveBeenCalledTimes(1);
    },
  );

  it("fails the stand when native counters cannot be collected", () => {
    const onBreach = vi.fn();
    watchStand("worker-0", 1, onBreach, 5000, () => { throw new Error("Operation not permitted"); });
    expect(onBreach).toHaveBeenCalledWith(expect.stringContaining("Operation not permitted"));
  });

  /** @implements REQ-236 */
  it("distinguishes a confirmed exit from a limit or sampling failure", () => {
    const onBreach = vi.fn();
    watchStand("worker-0", 123, onBreach, 5000, () => null);
    expect(onBreach).toHaveBeenCalledWith(expect.stringContaining("process 123 exited"), "exit");
  });
});

/** @implements REQ-225 */
describe("stand watchdog native process sampling", () => {
  const sample = vi.mocked(spawnSync);
  const output = (stdout: string, status = 0, stderr = "") => ({
    pid: 1, status, stdout, stderr, signal: null, output: [null, stdout, stderr],
  });

  it("reads native thread counts, including threads outside Python", () => {
    sample.mockReturnValueOnce(output('{"threads":2,"cpu":12.5}'));
    expect(sampleProcess(process.pid, "/stand/python")).toEqual({ threads: 2, cpu: 12.5 });
    expect(sample).toHaveBeenCalledWith("/stand/python", [
      expect.stringMatching(/sample-process\.py$/), String(process.pid),
    ], expect.objectContaining({ timeout: 2000 }));
  });

  it("does not treat denied process inspection as a missing process", () => {
    sample.mockReturnValue(output("", 1, "Operation not permitted"));
    expect(() => sampleProcess(process.pid)).toThrow("Operation not permitted");
  });

  it("rejects zero native threads", () => {
    sample.mockReturnValueOnce(output('{"threads":0,"cpu":0}'));
    expect(() => sampleProcess(process.pid)).toThrow("invalid process sample");
  });

  it("rejects a missing or malformed measurement", () => {
    sample.mockReturnValueOnce(output(""));
    expect(() => sampleProcess(process.pid)).toThrow();
    sample.mockReturnValueOnce(output("{}"));
    expect(() => sampleProcess(process.pid)).toThrow("invalid process sample");
  });

  it("returns null only after confirming the process has exited", () => {
    sample.mockReturnValueOnce(output("", 3));
    expect(sampleProcess(123)).toBeNull();
  });

  it("collects real native counters using the stand interpreter", async () => {
    const native = await vi.importActual<typeof import("node:child_process")>("node:child_process");
    sample.mockImplementation(native.spawnSync);
    const result = sampleProcess(process.pid, pythonBin());
    expect(result).not.toBeNull();
    expect(result!.threads).toBeGreaterThan(0);
    expect(Number.isInteger(result!.threads)).toBe(true);
    expect(result!.cpu).toBeGreaterThanOrEqual(0);
  });
});
