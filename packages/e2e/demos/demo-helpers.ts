import { test } from "@playwright/test";
import type { FilmOptions, FilmResult } from "@spec-editor/e2e-kit";

/**
 * Small glue shared by every `demos/*.spec.ts`, kept out of
 * `tests/helpers.ts` since it's demo-only (checks never touch `Film`).
 */

/** Videos/posters land directly in the run folder — see
 * `playwright.config.ts`'s `E2E_RUN_DIR` and `SCENARIOS.md`'s "where the
 * video lives": `runs/<timestamp>/<id>.mp4`. */
export function runDir(): string {
  const dir = process.env.E2E_RUN_DIR;
  if (!dir) throw new Error("E2E_RUN_DIR is not set — run through playwright.config.ts, not standalone");
  return dir;
}

/**
 * The `Film.start` options every `demos/*.spec.ts` passes, minus the one
 * thing that's per-scenario (`name`) — every call site was otherwise
 * identical (`outDir: runDir(), zoom: 1.15`), so `vertical: false` (owner
 * decision, 2026-09-19: videos are filmed only for the web version — the
 * vertical re-encode `packages/e2e-kit`'s `Film` produces by default is
 * unused output here) is set in exactly this one place rather than at
 * every one of those call sites. `packages/e2e-kit` itself stays a
 * verbatim port and is never edited — this only changes what THIS
 * package passes into it.
 */
export function filmOptions(name: string): FilmOptions {
  return { name, outDir: runDir(), zoom: 1.15, vertical: false };
}

/** Attaches a finished film's outputs to the current test so
 * `reporters/summary-reporter.ts` can list video/poster/seconds in
 * `summary.md`, and so they show up as attachments in the HTML report too. */
export async function attachFilm(result: FilmResult): Promise<void> {
  const info = test.info();
  await info.attach("demo-video", { path: result.master, contentType: "video/mp4" });
  if (result.vertical) {
    await info.attach("demo-video-vertical", { path: result.vertical, contentType: "video/mp4" });
  }
  await info.attach("demo-poster", { path: result.poster, contentType: "image/jpeg" });
  await info.attach("demo-seconds", { body: Buffer.from(result.seconds.toFixed(1)) });
}
