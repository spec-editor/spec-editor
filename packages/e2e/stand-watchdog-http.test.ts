import { spawnSync } from "node:child_process";
import path from "node:path";
import { expect, it } from "vitest";
import { pythonBin, REPO_ROOT } from "./stand.js";

/** @implements REQ-225 -- verify admission against real native threads and HTTP handlers. */
it("stand watchdog HTTP budget caps connection threads and reuses slots after retries", () => {
  const result = spawnSync(pythonBin(), [
    path.join(REPO_ROOT, "packages/e2e/fixtures/http-thread-probe.py"),
  ], {
    cwd: REPO_ROOT,
    env: { ...process.env, PYTHONPATH: REPO_ROOT },
    encoding: "utf8",
    timeout: 15_000,
  });
  expect(result.error, result.stderr).toBeUndefined();
  expect(result.status, result.stderr).toBe(0);
  const { uncapped, bounded } = JSON.parse(result.stdout);
  expect(uncapped.peaks[0] - uncapped.baseline).toBeGreaterThanOrEqual(96);
  expect(bounded.rejected).toEqual([256, 256]);
  for (const peak of bounded.peaks) {
    expect(peak - bounded.baseline).toBe(64);
    expect(peak).toBeLessThan(300);
  }
});
