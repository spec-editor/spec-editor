import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { GALLERY_VIDEOS } from "./demos/gallery-page.js";

/**
 * Default pruning age: days a run folder under `runs/` is kept when the project
 * settings set no `ops.e2e_runs_max_age_days`.
 *
 * @implements REQ-297
 */
export const RUNS_MAX_AGE_DAYS = 3;

/** The project's `local.yaml`, two levels above this harness. */
export const PROJECT_LOCAL_YAML = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "..", "..", "local.yaml",
);

/**
 * `ops.e2e_runs_max_age_days` of a `local.yaml`; null when absent or invalid.
 *
 * @implements REQ-297
 */
export function settingMaxAgeDays(localYaml: string = PROJECT_LOCAL_YAML): number | null {
  let text: string;
  try {
    text = fs.readFileSync(localYaml, "utf8");
  } catch {
    return null;
  }
  const block = /^ops:[^\S\n]*(?:#.*)?\n((?:(?:[ \t]+.*|[ \t]*(?:#.*)?)(?:\n|$))*)/m.exec(text);
  const value = block && /^[ \t]+e2e_runs_max_age_days:[ \t]*([0-9.]+)/m.exec(block[1]);
  const days = value ? Number(value[1]) : NaN;
  return Number.isFinite(days) && days >= 0 ? days : null;
}

/**
 * Pruning age in ms: `E2E_RUNS_MAX_AGE_DAYS` overrides the project setting,
 * which overrides the 3-day default.
 *
 * @implements REQ-297
 */
export function runsMaxAgeMs(
  env: NodeJS.ProcessEnv = process.env,
  localYaml: string = PROJECT_LOCAL_YAML,
): number {
  const override = Number(env.E2E_RUNS_MAX_AGE_DAYS);
  const days = env.E2E_RUNS_MAX_AGE_DAYS !== undefined && Number.isFinite(override) && override >= 0
    ? override
    : settingMaxAgeDays(localYaml) ?? RUNS_MAX_AGE_DAYS;
  return days * 86_400_000;
}

/** A run folder the release gallery page or a screencast video refers to. */
export function isKept(runFolder: string): boolean {
  return fs.existsSync(path.join(runFolder, "gallery", "index.html"))
    || GALLERY_VIDEOS.some((v) => fs.existsSync(path.join(runFolder, `${v.name}.mp4`)));
}

/**
 * Removes run folders under ``runsDir`` older than the configured age, except
 * kept ones (gallery / screencasts) and ``current``. Returns the removed names.
 *
 * @implements REQ-297
 */
export function pruneRuns(
  runsDir: string,
  opts: { now?: number; maxAgeMs?: number; current?: string } = {},
): string[] {
  const now = opts.now ?? Date.now();
  const maxAge = opts.maxAgeMs ?? runsMaxAgeMs();
  const current = opts.current ? path.resolve(opts.current) : "";
  if (!fs.existsSync(runsDir)) return [];
  const removed: string[] = [];
  for (const entry of fs.readdirSync(runsDir, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const folder = path.join(runsDir, entry.name);
    if (path.resolve(folder) === current || isKept(folder)) continue;
    try {
      if (now - fs.statSync(folder).mtimeMs <= maxAge) continue;
      fs.rmSync(folder, { recursive: true, force: true });
      removed.push(entry.name);
    } catch {
      // a folder of a concurrent run may vanish or be busy; pruning is best-effort
    }
  }
  return removed;
}
