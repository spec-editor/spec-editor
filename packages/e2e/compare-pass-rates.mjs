#!/usr/bin/env node
// @implements REQ-310 -- the pass rate of a full run on a runner and of the
// same run on the local stand differ by no more than the suite's flaky share.
// Usage: node compare-pass-rates.mjs <runner-run-dir> <local-run-dir>
// Reads Passed: N/M from summary.md, including skips in M. The full-run
// release-gate.json records the flaky counts; use the larger flaky/total share.
import fs from "node:fs";
import path from "node:path";

const [runner, local, ...extra] = process.argv.slice(2);
if (!runner || !local || extra.length) {
  console.error("usage: compare-pass-rates.mjs <runner-run-dir> <local-run-dir>");
  process.exit(2);
}

/** Read completed full-run evidence; missing results cannot establish parity.
 * @implements REQ-310
 */
const read = (dir) => {
  const gate = JSON.parse(fs.readFileSync(path.join(dir, "release-gate.json"), "utf8"));
  const summary = fs.readFileSync(path.join(dir, "summary.md"), "utf8");
  const match = /^Passed:\s*(\d+)\/(\d+)\s*\(/m.exec(summary);
  if (!match) throw new Error(`${dir}: summary has no Passed: N/M line`);
  const passed = Number(match[1]);
  const total = Number(match[2]);
  if (!Number.isSafeInteger(total) || total <= 0 || !Number.isSafeInteger(passed)
      || passed > total || gate.total !== total || !Number.isSafeInteger(gate.flaky)
      || gate.flaky < 0 || gate.flaky > total) {
    throw new Error(`${dir}: invalid or inconsistent full-run counts`);
  }
  if (!["passed", "failed"].includes(gate.status) || gate.unrun !== 0
      || gate.interrupted !== 0 || !Array.isArray(gate.errors) || gate.errors.length) {
    throw new Error(`${dir}: incomplete full run or errors outside tests`);
  }
  return { passed, total, flaky: gate.flaky };
};

try {
  const r = read(runner);
  const l = read(local);
  // Integer cross-products keep equality at the flaky-share boundary exact.
  const delta = BigInt(r.passed) * BigInt(l.total) - BigInt(l.passed) * BigInt(r.total);
  const difference = delta < 0n ? -delta : delta;
  const runnerFlaky = BigInt(r.flaky) * BigInt(l.total);
  const localFlaky = BigInt(l.flaky) * BigInt(r.total);
  const limit = runnerFlaky > localFlaky ? runnerFlaky : localFlaky;
  const denominator = r.total * l.total;
  const pct = (x) => `${(100 * x).toFixed(2)}%`;
  const ok = difference <= limit;
  console.log(`REQ-310: runner ${pct(r.passed / r.total)} (${r.passed}/${r.total}), local ${pct(l.passed / l.total)} (${l.passed}/${l.total}), difference ${pct(Number(difference) / denominator)}, flaky share ${pct(Number(limit) / denominator)}: ${ok ? "PASS" : "FAIL"}`);
  process.exitCode = ok ? 0 : 1;
} catch (error) {
  console.error(`REQ-310: FAIL: ${error.message}`);
  process.exitCode = 2;
}
