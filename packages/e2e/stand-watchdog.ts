import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

/**
 * @implements REQ-226
 *
 * Stand watchdog: samples the thread count and CPU of a stand's MCP server,
 * and reports a limit breach as a message naming the stand, the measured
 * value and the limit. `stand.ts` stops the stand on a breach and the
 * worker fixture fails the run with that message.
 */

/** @implements REQ-225 -- overrides may tighten the ceiling, never raise it. */
export const THREAD_LIMIT = Math.min(300, Number(process.env.E2E_STAND_THREAD_LIMIT ?? 300));
/** CPU limit in percent of one core (400 = four busy cores). */
export const CPU_LIMIT = Number(process.env.E2E_STAND_CPU_LIMIT ?? 400);
export const SAMPLE_INTERVAL_MS = Number(process.env.E2E_STAND_SAMPLE_MS ?? 5000);

export interface StandSample {
  threads: number;
  cpu: number;
}

const samplerPath = fileURLToPath(new URL("./sample-process.py", import.meta.url));

/**
 * @implements REQ-225
 * Native threads and CPU of `pid`, or null only when it is confirmed gone.
 * Permission errors and malformed output must never become a zero sample.
 */
export function sampleProcess(pid: number, python = "python3"): StandSample | null {
  // psutil reads native OS counters directly, including non-Python threads.
  // Use the stand interpreter so its dev dependencies are available without
  // relying on permission to launch the system's process-listing executable.
  const result = spawnSync(python, [samplerPath, String(pid)], { encoding: "utf8", timeout: 2000 });
  if (!result.error && result.status === 3) return null; // psutil.NoSuchProcess
  if (result.error || result.status !== 0) {
    throw new Error(`process ${pid} sampling failed: ${result.error?.message || result.stderr?.trim() || `exit ${result.status}`}`);
  }
  const { threads, cpu } = JSON.parse(result.stdout) as StandSample;
  if (!Number.isInteger(threads) || threads < 1 || !Number.isFinite(cpu) || cpu < 0) {
    throw new Error(`invalid process sample: threads=${threads}, cpu=${cpu}`);
  }
  return { threads, cpu };
}

/** The failure message of a sample over a limit, or null when within both. */
export function checkSample(
  name: string,
  sample: StandSample,
  limits: { threads: number; cpu: number } = { threads: THREAD_LIMIT, cpu: CPU_LIMIT },
): string | null {
  if (!Number.isInteger(sample.threads) || sample.threads < 1 || !Number.isFinite(sample.cpu) || sample.cpu < 0) {
    return `stand ${name} has an invalid process sample: threads=${sample.threads}, cpu=${sample.cpu}`;
  }
  if (sample.threads >= limits.threads) {
    return `stand ${name} reached the thread limit: ${sample.threads} threads measured, must stay below ${limits.threads}`;
  }
  if (sample.cpu > limits.cpu) {
    return `stand ${name} exceeded the CPU limit: ${sample.cpu}% measured, limit ${limits.cpu}%`;
  }
  return null;
}

/** @implements REQ-225 @implements REQ-226 — sample at launch, then every 5 s; fail once on a limit or missing measurement. */
export function watchStand(
  name: string,
  pid: number,
  onBreach: (message: string, reason?: "exit") => void,
  intervalMs = SAMPLE_INTERVAL_MS,
  sample: (pid: number) => StandSample | null = sampleProcess,
  onSample: (s: StandSample) => void = () => {},
): () => void {
  let timer: ReturnType<typeof setInterval> | undefined;
  let stopped = false;
  const stop = () => {
    stopped = true;
    clearInterval(timer);
  };
  const poll = () => {
    if (stopped) return;
    let message: string | null;
    try {
      const s = sample(pid);
      if (!s) {
        stop();
        onBreach(`stand ${name} could not be sampled: process ${pid} exited`, "exit");
        return;
      }
      onSample(s);
      message = checkSample(name, s);
    } catch (error) {
      message = `stand ${name} could not be sampled: ${error instanceof Error ? error.message : String(error)}`;
    }
    if (message) {
      stop();
      onBreach(message);
    }
  };
  poll();
  if (!stopped) {
    timer = setInterval(poll, intervalMs);
    timer.unref();
  }
  return stop;
}
