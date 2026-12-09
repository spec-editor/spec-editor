import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { afterEach, beforeEach, expect, test } from "vitest";
import { GALLERY_VIDEOS, readGalleryRecording, writeGalleryPage } from "./demos/gallery-page.js";

let dir: string;
beforeEach(() => { dir = fs.mkdtempSync(path.join(os.tmpdir(), "release-gallery-")); });
afterEach(() => fs.rmSync(dir, { force: true, recursive: true }));
const file = (name: string) => path.join(dir, name);
const listing = () => JSON.parse(fs.readFileSync(file("gallery/videos.json"), "utf8"));
function recording(name: string, offset = 2000) {
  const at = Math.floor(fs.statSync(dir).birthtimeMs) + offset;
  fs.writeFileSync(file(`${name}.mp4`), `video recorded at ${at}`);
  fs.writeFileSync(file(`${name}.captions.vtt`), `WEBVTT\n\n00:00:00.000 --> 00:00:03.000\nRecorded at ${at}\n`);
  const hash = (name: string) => createHash("sha256").update(fs.readFileSync(file(name))).digest("hex");
  const data = { warmupCompletedAt: at - 100, recordedAt: at, seconds: 30, video: `${name}.mp4`, captions: `${name}.captions.vtt`, videoSha256: hash(`${name}.mp4`), captionsSha256: hash(`${name}.captions.vtt`) };
  fs.writeFileSync(file(`${name}.recording.json`), JSON.stringify(data));
  return data;
}

/** @implements REQ-286 */
test("lists exactly the two screencasts with their captions, no separate model-browsing film beside the screenshots", () => {
  fs.mkdirSync(file("gallery"));
  fs.writeFileSync(file("gallery/design-text-light.png"), "screenshot");
  fs.writeFileSync(file("gallery/videos.png"), "previous gallery screenshot");
  for (const name of ["main-path", "main-path-older", "traceability-older"]) recording(name, 1000);
  const recordings = GALLERY_VIDEOS.map(video => ({ ...video, ...recording(video.name) }));
  const html = fs.readFileSync(writeGalleryPage(dir), "utf8");
  expect(GALLERY_VIDEOS.map(v => v.name)).toEqual(["main-path", "traceability"]);
  expect(html).not.toContain("model-browsing");
  expect(html).not.toContain("-older");
  expect(html).not.toContain('src="videos.png"');
  for (const video of GALLERY_VIDEOS) {
    expect(html).toContain(`href="../${video.name}.mp4"`);
    expect(html).toContain(`href="../${video.name}.captions.vtt"`);
  }
  expect(html).toContain('src="design-text-light.png"');
  expect(listing()).toEqual({ runFolder: dir, videos: recordings.map(video => ({
    ...video, video: `../${video.name}.mp4`, captions: `../${video.name}.captions.vtt`,
  })) });
});

test("an earlier video without completed warm-up evidence is not published", () => {
  fs.writeFileSync(file("main-path.mp4"), "earlier recording");
  expect(fs.readFileSync(writeGalleryPage(dir), "utf8")).not.toContain('data-gallery-video="main-path"');
  expect(listing().videos).toEqual([]);
});

test.each(["mp4", "captions.vtt"])("rejects a stale or replaced %s paired with old recording evidence", suffix => {
  recording("traceability");
  fs.writeFileSync(file(`traceability.${suffix}`), "old file");
  expect(() => writeGalleryPage(dir)).toThrow("latest verified warm-up recording");
});

test("a new recording replaces the previous entry instead of adding a duplicate", () => {
  const previous = recording("main-path");
  writeGalleryPage(dir);
  const latest = recording("main-path", 4000);
  const html = fs.readFileSync(writeGalleryPage(dir), "utf8");
  expect(html.match(/data-gallery-video="main-path"/g)).toHaveLength(1);
  expect(html).toContain(`data-recorded-at="${latest.recordedAt}"`);
  expect(html).not.toContain(`data-recorded-at="${previous.recordedAt}"`);
  expect(listing().videos).toHaveLength(1);
  expect(listing().videos[0]).toMatchObject({ name: "main-path", recordedAt: latest.recordedAt });
});

test.each(["main-path", "traceability"])("rejects a completed %s recording copied from an earlier run", name => {
  recording(name, -2000);
  expect(() => writeGalleryPage(dir)).toThrow("latest verified warm-up recording");
  expect(fs.existsSync(file("gallery/index.html"))).toBe(false);
  expect(fs.existsSync(file("gallery/videos.json"))).toBe(false);
});

test("rejects evidence claiming that recording preceded warm-up", () => {
  const data = recording("traceability");
  fs.writeFileSync(file("traceability.recording.json"), JSON.stringify({ ...data, warmupCompletedAt: data.recordedAt + 1 }));
  expect(() => readGalleryRecording(dir, "traceability")).toThrow("latest verified warm-up recording");
});
