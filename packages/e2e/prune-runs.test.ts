import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import { pruneRuns, RUNS_MAX_AGE_DAYS, runsMaxAgeMs, settingMaxAgeDays } from "./prune-runs.js";

/** @implements REQ-297 */
let dir: string;
const DAY = 86_400_000;
beforeEach(() => { dir = fs.mkdtempSync(path.join(os.tmpdir(), "prune-runs-")); });
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

function run(name: string, ageDays: number, files: string[] = []): string {
  const folder = path.join(dir, name);
  fs.mkdirSync(folder, { recursive: true });
  for (const f of files) {
    fs.mkdirSync(path.dirname(path.join(folder, f)), { recursive: true });
    fs.writeFileSync(path.join(folder, f), "x");
  }
  const t = new Date(Date.now() - ageDays * DAY);
  fs.utimesSync(folder, t, t);
  return folder;
}

test("REQ-297: folders older than the configured age are removed, younger stay", () => {
  run("old", 30);
  run("fresh", 1);
  expect(pruneRuns(dir, { maxAgeMs: 7 * DAY })).toEqual(["old"]);
  expect(fs.existsSync(path.join(dir, "old"))).toBe(false);
  expect(fs.existsSync(path.join(dir, "fresh"))).toBe(true);
});

test("REQ-297: a folder referenced by the gallery or a screencast stays", () => {
  run("gallery-run", 30, ["gallery/index.html"]);
  run("film-run", 30, ["main-path.mp4"]);
  run("plain", 30, ["summary.md"]);
  expect(pruneRuns(dir, { maxAgeMs: 7 * DAY })).toEqual(["plain"]);
});

test("REQ-297: the current run is never removed", () => {
  const cur = run("cur", 30);
  expect(pruneRuns(dir, { current: cur, maxAgeMs: 7 * DAY })).toEqual([]);
});

test("REQ-297: the age is read from one setting", () => {
  const missing = path.join(dir, "no-local.yaml");
  expect(runsMaxAgeMs({}, missing)).toBe(RUNS_MAX_AGE_DAYS * DAY);
  expect(runsMaxAgeMs({ E2E_RUNS_MAX_AGE_DAYS: "2" }, missing)).toBe(2 * DAY);
  run("three", 3);
  expect(pruneRuns(dir, { maxAgeMs: runsMaxAgeMs({ E2E_RUNS_MAX_AGE_DAYS: "2" }, missing) })).toEqual(["three"]);
});

test("REQ-297 E1: with no setting and no override a 4-day-old run goes, a 2-day-old one stays", () => {
  expect(RUNS_MAX_AGE_DAYS).toBe(3);
  const maxAgeMs = runsMaxAgeMs({}, path.join(dir, "no-local.yaml"));
  run("four", 4);
  run("two", 2);
  expect(pruneRuns(dir, { maxAgeMs })).toEqual(["four"]);
  expect(fs.existsSync(path.join(dir, "two"))).toBe(true);
});

test("REQ-297 E2: an old run with gallery or screencast output stays at the default age", () => {
  const maxAgeMs = runsMaxAgeMs({}, path.join(dir, "no-local.yaml"));
  run("gallery-run", 4, ["gallery/index.html"]);
  run("film-run", 4, ["main-path.mp4"]);
  expect(pruneRuns(dir, { maxAgeMs })).toEqual([]);
});

test("REQ-297 E1: the age is read from ops.e2e_runs_max_age_days; the env variable overrides it", () => {
  const settings = path.join(os.tmpdir(), `prune-runs-local-${process.pid}.yaml`);
  fs.writeFileSync(settings, "port: 3000\nops:\n  # housekeeping\n  e2e_runs_keep: 20\n  e2e_runs_max_age_days: 5\nother:\n  e2e_runs_max_age_days: 9\n");
  try {
    expect(settingMaxAgeDays(settings)).toBe(5);
    expect(runsMaxAgeMs({}, settings)).toBe(5 * DAY);
    expect(runsMaxAgeMs({ E2E_RUNS_MAX_AGE_DAYS: "1" }, settings)).toBe(1 * DAY);
  } finally {
    fs.rmSync(settings, { force: true });
  }
});
