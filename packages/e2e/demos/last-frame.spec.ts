import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { runDir } from "./demo-helpers.js";
import { outlinePixels } from "./film-frames.js";

/** Detection threshold: a 4 px outline of a real target is thousands of pixels. */
const GONE = 150;
/** The release screencasts; `run.sh` films them into this run folder first. */
const SCREENCASTS = ["main-path", "traceability"] as const;

/** No frame keeps the click outline of an earlier step (SRC-BUG-1189).
 * @implements REQ-284 @implements REQ-285
 */
test("release screencasts end every step and the film without a stale click outline @release-demo-last-frame", async () => {
  test.setTimeout(300_000);
  for (const name of SCREENCASTS) {
    const file = path.join(runDir(), `${name}.recording.json`);
    expect(fs.existsSync(file), `${name} was filmed in this run`).toBe(true);
    const rec = JSON.parse(fs.readFileSync(file, "utf8"));
    const video = path.join(runDir(), rec.video);
    const baseline = await outlinePixels(video, 0);
    for (const cue of rec.cues as { end: number; text: string }[]) {
      const at = Math.max(0, Math.min(cue.end, rec.seconds) - 0.1);
      expect(await outlinePixels(video, at), `${rec.video} step end "${cue.text}"`).toBeLessThan(baseline + GONE);
    }
    expect(await outlinePixels(video, -0.1), `${rec.video} last frame`).toBeLessThan(baseline + GONE);
    if (name === "main-path") {
      // The final step outlines nothing (checked above) and leaves the cursor on the Code panel (@implements files).
      const { finalCursor: c, finalTarget: t } = rec;
      expect(rec.cues.at(-1).text).toContain("Code panel");
      expect(c.x).toBeGreaterThanOrEqual(t.x);
      expect(c.x).toBeLessThanOrEqual(t.x + t.width);
      expect(c.y).toBeGreaterThanOrEqual(t.y);
      expect(c.y).toBeLessThanOrEqual(t.y + t.height);
    }
  }
});

/** The main-path demo exited 0 (`run.sh` films before checking) and left its mp4 and captions.
 * @implements REQ-284
 */
test("main-path screencast and captions exist, last frame keeps no Code panel outline @release-demo-last-frame", async () => {
  for (const file of ["main-path.mp4", "main-path.captions.vtt"]) {
    expect(fs.statSync(path.join(runDir(), file)).size, `${file} is in the run folder`).toBeGreaterThan(0);
  }
  const rec = JSON.parse(fs.readFileSync(path.join(runDir(), "main-path.recording.json"), "utf8"));
  const video = path.join(runDir(), rec.video);
  expect(await outlinePixels(video, -0.1), "last frame").toBeLessThan((await outlinePixels(video, 0)) + GONE);
});

/** The whole demo set: exactly the two screencasts with captions, no model-browsing file (SRC-1210).
 * @implements REQ-284 @implements REQ-285
 */
test("demo set holds exactly the main-path and traceability films, no model-browsing.mp4 @release-demo-last-frame", () => {
  const run = runDir();
  const files = fs.readdirSync(run);
  expect(files.filter(f => f.endsWith(".mp4")).sort(), "the demo set's mp4 files").toEqual(["main-path.mp4", "traceability.mp4"]);
  for (const name of SCREENCASTS) {
    for (const file of [`${name}.mp4`, `${name}.captions.vtt`]) {
      expect(fs.statSync(path.join(run, file)).size, `${file} is in the run folder`).toBeGreaterThan(0);
    }
  }
  expect(files.filter(f => f.startsWith("model-browsing")), "no model-browsing file in the demo run").toEqual([]);
});

/** The traceability film alone (REQ-285): mp4 and captions in the run folder, under three minutes,
 * no stale click outline at step ends or in the last frame, and no main-path file (`run.sh` films only this spec).
 * @implements REQ-285
 */
test("traceability screencast, captions and frames are in the run folder, no main-path file @release-demo-set @release-demo-traces-set", async () => {
  test.setTimeout(300_000);
  const run = runDir();
  for (const file of ["traceability.mp4", "traceability.captions.vtt", "traceability.recording.json"]) {
    expect(fs.statSync(path.join(run, file)).size, `${file} is in the run folder`).toBeGreaterThan(0);
  }
  expect(fs.readdirSync(run).filter(f => f.startsWith("main-path")), "no main-path file in this run").toEqual([]);
  const rec = JSON.parse(fs.readFileSync(path.join(run, "traceability.recording.json"), "utf8"));
  expect(rec.seconds, "under three minutes").toBeLessThan(180);
  expect(rec.cues.length, "captions").toBeGreaterThan(0);
  expect(rec.cues[0].text, "the first caption is the title").toMatch(/Traces/);
  expect(fs.readFileSync(path.join(run, rec.captions), "utf8")).toContain(rec.cues[0].text);
  const video = path.join(run, rec.video);
  const baseline = await outlinePixels(video, 0);
  for (const cue of rec.cues as { end: number; text: string }[]) {
    const at = Math.max(0, Math.min(cue.end, rec.seconds) - 0.1);
    expect(await outlinePixels(video, at), `step end "${cue.text}"`).toBeLessThan(baseline + GONE);
  }
  expect(await outlinePixels(video, -0.1), "last frame").toBeLessThan(baseline + GONE);
});
