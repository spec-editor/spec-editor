import { execFile } from "node:child_process";
import fsp from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { afterAll, beforeAll, expect, test } from "vitest";
import { outlinePixels, videoSeconds } from "./demos/film-frames.js";

const run = promisify(execFile);
/** Detection threshold: a 4 px outline of a real target is thousands of pixels. */
const GONE = 150;
let dir: string;
let stale: string;
let clean: string;
let chart: string;

/** 4 s, 160x120, with an orange outline (the click highlight) shown over the given window. */
async function film(file: string, outlineUntil: number, vf?: string): Promise<void> {
  await run("ffmpeg", [
    "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:size=160x120:rate=10:duration=4",
    "-vf", vf ?? `drawbox=x=20:y=20:w=100:h=60:color=0xe87900:t=4:enable='lt(t,${outlineUntil})'`,
    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", file,
  ]);
}

beforeAll(async () => {
  dir = await fsp.mkdtemp(path.join(os.tmpdir(), "film-frames-"));
  stale = path.join(dir, "stale.mp4");
  clean = path.join(dir, "clean.mp4");
  chart = path.join(dir, "chart.mp4");
  await film(stale, 99);
  await film(clean, 2);
  // A Traces chart segment (#f28e2b) with encoding-like noise and no outline.
  await film(chart, 0, "drawbox=x=20:y=20:w=100:h=60:color=0xf28e2b:t=fill,noise=alls=4:allf=t");
});
afterAll(async () => { if (dir) await fsp.rm(dir, { recursive: true, force: true }); });

/** @implements REQ-284 @implements REQ-285 */
test("detects a click outline left on the last frame", async () => {
  expect(await outlinePixels(stale, -0.1)).toBeGreaterThan(GONE);
  expect(await outlinePixels(stale, 1)).toBeGreaterThan(GONE);
});

/** @implements REQ-284 @implements REQ-285 */
test("places a wall-clock moment on the video timeline stretched by fast frames", () => {
  const timeline = { fps: 30, maxHold: 180, tailHold: 1.6 };
  // 99 frames 10 ms apart: each is held for 1/30 s, so those 0.99 s last 3.3 s in the MP4.
  const frames = [...Array.from({ length: 100 }, (_, i) => ({ t: 10_000 + i * 10 })), { t: 12_000 }];
  expect(videoSeconds(frames, 9_000, timeline)).toBe(0);
  expect(videoSeconds(frames, 10_500, timeline)).toBeCloseTo(50 / 30);
  expect(videoSeconds(frames, 11_500, timeline)).toBeCloseTo(99 / 30 + 0.51);
  expect(videoSeconds(frames, 20_000, timeline)).toBeCloseTo(99 / 30 + 1.01 + 1.6);
});

/** @implements REQ-284 @implements REQ-285 */
test("finds no outline after the step that drew it has ended", async () => {
  expect(await outlinePixels(clean, 1)).toBeGreaterThan(GONE);
  expect(await outlinePixels(clean, 3)).toBeLessThan(GONE);
  expect(await outlinePixels(clean, -0.1)).toBeLessThan(GONE);
});

/** The Traces chart's orange is no outline (REQ-284#AC-5).
 * @implements REQ-284 @implements REQ-285
 */
test("does not count the Traces chart's orange segments as an outline", async () => {
  expect(await outlinePixels(chart, 1)).toBeLessThan(GONE);
  expect(await outlinePixels(chart, -0.1)).toBeLessThan(GONE);
});
