import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { Film, type FilmOptions, type FilmResult, type FrameStamp, type TimelineOptions } from "@spec-editor/e2e-kit";
import { installFilmPresentation } from "./film-presentation.js";
import { verifyScreencastArtifacts } from "./film-artifacts.js";
import { videoSeconds } from "./film-frames.js";
import { mcpCallTool } from "../tests/helpers.js";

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

/** One caption and the frame showing its target. Times are seconds of the MP4 (see `retime`). */
export interface Cue { start: number; end: number; text: string; frame: string }

export type Present = (text: string, target: Locator, action?: () => Promise<unknown>, ready?: () => Promise<unknown>) => Promise<void>;

/**
 * Captions of a screencast (REQ-284, REQ-285). Each one is drawn on the film
 * in the page and recorded with its time in the video. A frame for every cue
 * proves that the cursor, caption and target highlight were visible together.
 * `save()` writes `<name>.captions.vtt` next to the film's mp4.
 *
 * @implements REQ-284
 * @implements REQ-285
 */
export class Captions {
  readonly cues: Cue[] = [];
  /** Box of the last presented target; the closing cursor stays on it. */
  lastBox: { x: number; y: number; width: number; height: number } | null = null;

  /** `voice`: length in seconds of each caption's voice-over line (`run.sh --narrate`). */
  constructor(private readonly name: string, private readonly page: Page, private readonly t0: number,
    private readonly voice?: Map<string, number>) {}

  /** Pause after a step's action: 2.2 s, or longer so that the step's
   * voice-over line ends half a second before the next caption. */
  private hold(text: string, shownAt: number): number {
    if (!this.voice) return 2200;
    const seconds = this.voice.get(text);
    if (seconds === undefined) throw new Error(`No voice-over line for caption: ${text}`);
    return Math.max(2200, shownAt + seconds * 1000 + 500 - 400 - Date.now());
  }

  present: Present = async (text, target, action, ready) => {
    const page = this.page;
    await target.scrollIntoViewIfNeeded();
    await expect(target).toBeInViewport();
    await page.evaluate(text => window.__releaseFilm.caption(text), text);
    const shownAt = Date.now();
    const start = this.cues.length === 0 ? 0 : (Date.now() - this.t0) / 1000;
    const box = await target.boundingBox();
    if (!box) throw new Error(`Caption target has no box: ${text}`);
    this.lastBox = box;
    const viewport = page.viewportSize()!;
    await page.mouse.move(Math.max(0, Math.min(viewport.width - 30, box.x + box.width / 2)),
      Math.max(0, Math.min(viewport.height - 38, box.y + Math.min(box.height / 2, 40))), { steps: 12 });
    await target.evaluate(el => window.__releaseFilm.mark(el));
    await expect(page.getByTestId("film-cursor")).toBeVisible();
    await expect(page.getByTestId("film-highlight")).toBeVisible();
    await expect(page.getByTestId("film-caption")).toHaveText(text);
    // Let the target and its caption be read before the click changes the view.
    await page.waitForTimeout(650);
    const frame = `${this.name}.frames/${String(this.cues.length + 1).padStart(2, "0")}.png`;
    await page.screenshot({ path: path.join(runDir(), frame) });
    if (action) await action();
    if (ready) await ready();
    // When clicking triggered a view/layout change, clear the old click box
    // before the reading hold so it never lingers at stale coordinates.
    if (action) await page.evaluate(() => window.__releaseFilm.unmark());
    await page.waitForTimeout(this.hold(text, shownAt));
    // The step is over: ensure no outline survives into the next step.
    await page.evaluate(() => window.__releaseFilm.unmark());
    await page.waitForTimeout(400);
    await assertCleanFilm(page);
    this.cues.push({ start, end: (Date.now() - this.t0) / 1000, text, frame });
  };

  /** Moves the cues from the wall clock onto the video's own timeline. */
  retime(toVideo: (wallMs: number) => number): void {
    for (const cue of this.cues) {
      cue.start = toVideo(this.t0 + cue.start * 1000);
      cue.end = toVideo(this.t0 + cue.end * 1000);
    }
  }

  /** WebVTT text of the cues. */
  vtt(): string {
    const ts = (s: number) => {
      const ms = Math.round(s * 1000);
      const p = (n: number, w = 2) => String(n).padStart(w, "0");
      return `${p(Math.floor(ms / 3_600_000))}:${p(Math.floor(ms / 60_000) % 60)}:${p(Math.floor(ms / 1000) % 60)}.${p(ms % 1000, 3)}`;
    };
    return "WEBVTT\n\n" + this.cues.map((c, i) => `${i + 1}\n${ts(c.start)} --> ${ts(c.end)}\n${c.text}\n`).join("\n");
  }

  save(): string {
    const file = path.join(runDir(), `${this.name}.captions.vtt`);
    fs.writeFileSync(file, this.vtt());
    return file;
  }
}

/**
 * Film options of a screencast: real-time pacing (no collapsed pauses) so captions
 * match the video. Page-owned effects work in screenshots as well as MP4s;
 * Film's transient action labels are unnecessary. Zoom 1 keeps overlay geometry
 * in the same coordinates as Playwright's mouse and element bounding boxes.
 */
export function screencastOptions(name: string): FilmOptions & TimelineOptions {
  return { ...filmOptions(name), zoom: 1, actions: false, fps: 30, maxHold: 180, tailHold: 1.6 };
}

/** Starts Film and keeps the stamps of the frames it receives, in its order,
 * so cue times can be placed on the video's timeline (`videoSeconds`).
 * @implements REQ-284 @implements REQ-285
 */
async function startFilm(page: Page, options: FilmOptions): Promise<{ film: Film; frames: FrameStamp[] }> {
  const frames: FrameStamp[] = [];
  const screencast = page.screencast;
  const start = screencast.start;
  screencast.start = o => start.call(screencast, { ...o, onFrame: frame => {
    frames.push({ t: frame.timestamp });
    return o?.onFrame?.(frame);
  } });
  try {
    return { film: await Film.start(page, options), frames };
  } finally {
    screencast.start = start;
  }
}

/** REQ-284 / REQ-285: every screencast is under three minutes. */
export const SCREENCAST_MAX_SECONDS = 180;

/** Fail for a transient error too, even if it disappeared before a caption.
 * @implements REQ-284 @implements REQ-285
 */
async function assertCleanFilm(page: Page): Promise<void> {
  const problems = await page.evaluate(() => {
    window.__releaseFilm.check();
    return [...window.__releaseFilm.problems];
  });
  expect(problems, "the entire recording is free of errors, alarms and long spinners").toEqual([]);
}

/** Voice-over (`run.sh --narrate`): `narration/narrate.py` synthesizes the lines
 * of `narration/<name>.yaml` before the recording and mixes them, with the
 * music, under the film after it. Without it the film keeps its fixed pauses
 * and has no sound.
 * @implements REQ-284 @implements REQ-285
 */
const NARRATE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../narration/narrate.py");

/** Runs narrate.py and returns the path it prints last. */
function narrate(args: string[]): string {
  const venv = path.resolve(path.dirname(NARRATE), "../../../.venv/bin/python");
  const python = process.env.NARRATION_PYTHON ?? (fs.existsSync(venv) ? venv : "python3");
  const result = spawnSync(python, [NARRATE, ...args], { encoding: "utf8", timeout: 300_000 });
  if (result.status !== 0) throw new Error(`narrate.py ${args.join(" ")} failed: ${result.stderr || result.error?.message}`);
  return result.stdout.trim().split("\n").pop()!;
}

/** Length of every caption's voice-over line, or nothing when the film is silent. */
function voiceLines(name: string): Map<string, number> | undefined {
  if (process.env.SCREENCAST_NARRATION !== "1") return undefined;
  const manifest = JSON.parse(fs.readFileSync(narrate(["synth", name]), "utf8")) as { lines: { caption: string; seconds: number }[] };
  return new Map(manifest.lines.map(line => [line.caption, line.seconds]));
}

/** Run exactly the same clicks on the same page/stand before starting Film.
 * `prepare` restores the opening view outside the capture; `walk` never reloads.
 * @implements REQ-284 @implements REQ-285 @implements REQ-286
 */
export async function recordScreencast(page: Page, name: string, title: string,
  prepare: () => Promise<void>, walk: (present: Present) => Promise<void>): Promise<void> {
  fs.rmSync(path.join(runDir(), `${name}.recording.json`), { force: true });
  const voice = voiceLines(name);
  const errors: string[] = [];
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("theme", "light"));
  await prepare();
  await walk(async (_text, _target, action, ready) => {
    if (action) await action();
    if (ready) await ready();
  });
  const warmupCompletedAt = Date.now();
  // Cold-pass diagnostics do not belong to the recorded pass. Visible errors
  // that survived it still fail the opening-frame check below.
  errors.length = 0;
  await prepare();
  await page.evaluate(installFilmPresentation, title);
  await assertCleanFilm(page);
  await expect(page.getByTestId("film-cursor")).toBeVisible();
  await expect(page.getByTestId("film-caption")).toHaveText(title);
  const recordedAt = Date.now();
  const options = screencastOptions(name);
  const { film, frames } = await startFilm(page, options);
  const captions = new Captions(name, page, recordedAt, voice);
  await walk(captions.present);
  await assertCleanFilm(page);
  // A final changed frame retains the last caption's whole reading pause in
  // Film's change-driven frame stream, before its fixed closing tail.
  // The cursor stays on the last target (a small move keeps the stream changing).
  const last = captions.lastBox!;
  const finalCursor = { x: last.x + last.width / 2, y: last.y + Math.min(last.height / 2, 40) };
  await page.mouse.move(finalCursor.x + 4, finalCursor.y, { steps: 4 });
  await page.waitForTimeout(150);
  film.poster();
  await page.evaluate(() => window.__releaseFilm.stop());
  const result = await film.stop();
  captions.retime(wallMs => videoSeconds(frames, wallMs, options));
  captions.save();
  expect(result.seconds, "screencast is under three minutes").toBeLessThan(SCREENCAST_MAX_SECONDS);
  expect(errors, "recorded pass must not log errors").toEqual([]);
  await verifyScreencastArtifacts(result, captions.cues);
  const digest = (file: string) => createHash("sha256").update(fs.readFileSync(file)).digest("hex");
  fs.writeFileSync(path.join(runDir(), `${name}.recording.json`), JSON.stringify({
    warmupCompletedAt, recordedAt, stand: new URL(page.url()).origin, seconds: result.seconds,
    video: path.basename(result.master), captions: `${name}.captions.vtt`, cues: captions.cues,
    finalCursor: { x: finalCursor.x + 4, y: finalCursor.y }, finalTarget: last,
    videoSha256: digest(result.master), captionsSha256: digest(path.join(runDir(), `${name}.captions.vtt`)),
  }, null, 2));
  if (voice) {
    // Into runs/<run>/voiceover/: the run folder itself holds exactly the silent films (AC-9, REQ-286).
    await test.info().attach("demo-video-voiceover", { path: narrate(["mix", runDir(), name]), contentType: "video/mp4" });
  }
  await attachFilm(result);
  await test.info().attach("demo-captions", { path: path.join(runDir(), `${name}.captions.vtt`), contentType: "text/vtt" });
}

/** The browsing stand does not run a delivery pipeline. Its pipeline status
 * control is unrelated to this design-only presentation. Content errors remain
 * observable by the recording guard.
 */
export async function prepareScreencastPage(page: Page): Promise<void> {
  await page.addStyleTag({ content: ".appbar-pipeline-wrap { display: none !important; }" });
  const reset = page.getByTestId("tree-reset-filters");
  await expect(reset).toBeVisible({ timeout: 60_000 });
  if (await reset.isEnabled()) await reset.click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__):visible, .error-state:visible, .error-banner:visible, [data-testid="design-section-skeleton"]:visible, .loading-state:visible')).toHaveCount(0, { timeout: 60_000 });
}

/**
 * Waits until the stand's MCP server finishes its initial pipeline warm-up
 * (lifecycle.state !== "starting") so large-model diagram loads do not contend
 * with warm-up projection/inbox work on startup.
 */
export async function waitForStandWarmup(mcpPort: number, timeoutMs = 150_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const raw = await mcpCallTool(mcpPort, "pipeline_status", {});
      const parsed = raw ? (JSON.parse(raw) as { lifecycle?: { state?: string } }) : null;
      if (parsed?.lifecycle?.state !== "starting") return;
    } catch {
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 1_000));
  }
}
