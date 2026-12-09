import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { expect, test } from "@playwright/test";
import { writeGalleryPage } from "./gallery-page.js";
import { runDir } from "./demo-helpers.js";

const SCREENCASTS = ["main-path", "traceability"] as const;

/** @implements REQ-286 */
test("gallery page lists only this run's re-recorded screencasts with captions @release-gallery-videos", async ({ page }, testInfo) => {
  const run = runDir();
  const runStartedAt = Math.floor(fs.statSync(run).birthtimeMs);
  writeGalleryPage(run);
  // Serve the actual generated files through Playwright: no extra gallery server.
  await page.route("https://release-gallery.test/**", async route => {
    const relative = new URL(route.request().url()).pathname.slice(1);
    const file = path.join(run, relative);
    if (!fs.existsSync(file)) return route.fulfill({ status: 404, body: "Missing gallery artifact" });
    const contentType = file.endsWith(".json") ? "application/json" : file.endsWith(".vtt") ? "text/vtt" : file.endsWith(".mp4") ? "video/mp4" : file.endsWith(".png") ? "image/png" : "text/html";
    await route.fulfill({ status: 200, contentType, body: fs.readFileSync(file) });
  });
  await page.goto("https://release-gallery.test/gallery/index.html");
  await expect(page.getByRole("heading", { name: "Release gallery", exact: true })).toBeVisible();
  await expect(page.locator("[data-gallery-video]")).toHaveCount(2);
  // Keep the expected set independent of the generator's allowlist. This also
  // excludes a model-browsing entry, duplicates, and links into earlier run folders.
  expect(await page.locator('a[href$=".mp4"], a[href$=".vtt"]').evaluateAll(links => links.map(link => link.getAttribute("href"))))
    .toEqual(SCREENCASTS.flatMap(name => [`../${name}.mp4`, `../${name}.captions.vtt`]));
  expect(await page.locator("video").evaluateAll(players => players.map(player => player.getAttribute("src"))))
    .toEqual(SCREENCASTS.map(name => `../${name}.mp4`));

  const listing = await page.evaluate(async () => (await fetch("videos.json")).json());
  expect(listing.runFolder).toBe(path.resolve(run));
  expect(listing.videos.map((video: { name: string }) => video.name)).toEqual([...SCREENCASTS]);
  for (const name of SCREENCASTS) {
    const entry = page.locator(`[data-gallery-video="${name}"]`);
    await expect(entry.getByRole("link", { name: `${name}.mp4`, exact: true })).toHaveAttribute("href", `../${name}.mp4`);
    const player = entry.locator("video");
    await player.evaluate(el => {
      const video = el as HTMLVideoElement;
      video.preload = "auto";
      video.load();
    });
    await expect.poll(() => player.evaluate(el => Number.isFinite((el as HTMLVideoElement).duration) && (el as HTMLVideoElement).duration > 0)).toBe(true);
    const recording = JSON.parse(fs.readFileSync(path.join(run, `${name}.recording.json`), "utf8"));
    expect(recording.warmupCompletedAt, `${name} warmed up in this run`).toBeGreaterThanOrEqual(runStartedAt);
    expect(recording.recordedAt).toBeGreaterThanOrEqual(recording.warmupCompletedAt);
    await expect(entry).toHaveAttribute("data-recorded-at", String(recording.recordedAt));
    await expect(entry.getByRole("link", { name: `${name}.captions.vtt`, exact: true })).toHaveAttribute("href", `../${name}.captions.vtt`);
    await expect(player.locator("track")).toHaveAttribute("src", `../${name}.captions.vtt`);
    await expect.poll(() => player.evaluate(el => (el as HTMLVideoElement).textTracks[0]?.cues?.length ?? 0)).toBeGreaterThan(0);
    expect(await player.evaluate(el => Array.from((el as HTMLVideoElement).textTracks[0].cues!, cue => (cue as VTTCue).text)))
      .toEqual(recording.cues.map((cue: { text: string }) => cue.text));
    expect(await player.evaluate(el => (el as HTMLVideoElement).duration)).toBeLessThan(180);
    // Decode the first frame before saving the judge's gallery screenshot.
    await expect.poll(() => player.evaluate(el => (el as HTMLVideoElement).readyState)).toBeGreaterThanOrEqual(2);
    const listed = listing.videos.find((video: { name: string }) => video.name === name);
    expect(listed).toMatchObject({
      video: `../${name}.mp4`, captions: `../${name}.captions.vtt`,
      warmupCompletedAt: recording.warmupCompletedAt, recordedAt: recording.recordedAt, seconds: recording.seconds,
    });
    for (const [file, digest] of [[listed.video, listed.videoSha256], [listed.captions, listed.captionsSha256]]) {
      const media = path.resolve(run, "gallery", file);
      expect(path.dirname(media)).toBe(path.resolve(run));
      expect(fs.statSync(media).size).toBeGreaterThan(0);
      expect(createHash("sha256").update(fs.readFileSync(media)).digest("hex")).toBe(digest);
    }
    const copies = fs.readdirSync(run).filter(file => file.startsWith(name) && /\.(mp4|vtt)$/.test(file)).sort();
    expect(copies).toEqual([`${name}.captions.vtt`, `${name}.mp4`]);
  }
  const screenshot = path.join(run, "gallery", "videos.png");
  await page.screenshot({ path: screenshot, fullPage: true });
  await testInfo.attach("release-gallery-page", { path: screenshot, contentType: "image/png" });
  await testInfo.attach("release-gallery-listing", { path: path.join(run, "gallery", "videos.json"), contentType: "application/json" });
  await testInfo.attach("release-gallery-html", { path: path.join(run, "gallery", "index.html"), contentType: "text/html" });
});
