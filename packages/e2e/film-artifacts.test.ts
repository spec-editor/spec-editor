import { execFile } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { afterAll, beforeAll, expect, test } from "vitest";
import { verifyFilmArtifacts, verifyScreencastArtifacts } from "./demos/film-artifacts.js";

/** @implements REQ-200 */
const run = promisify(execFile);
let dir: string;
let media: { master: string; poster: string };

beforeAll(async () => {
  dir = await fs.mkdtemp(path.join(os.tmpdir(), "release-demo-media-"));
  media = { master: path.join(dir, "main-path.mp4"), poster: path.join(dir, "main-path.jpg") };
  await run("ffmpeg", [
    "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=5:duration=3",
    "-c:v", "libx264", "-pix_fmt", "yuv420p", media.master,
    "-frames:v", "1", media.poster,
  ]);
  await run("ffmpeg", ["-nostdin", "-v", "error", "-i", media.master, "-frames:v", "1", path.join(dir, "caption.png")]);
});

afterAll(async () => {
  if (dir) await fs.rm(dir, { recursive: true, force: true });
});

test("decodes a real MP4 and its poster", async () => {
  await expect(verifyFilmArtifacts(media)).resolves.toBeUndefined();
});

for (const key of ["master", "poster"] as const) {
  test(`rejects a missing ${key}`, async () => {
    await expect(verifyFilmArtifacts({ ...media, [key]: path.join(dir, `missing-${key}`) }))
      .rejects.toThrow("ENOENT");
  });

  test(`rejects an empty ${key}`, async () => {
    const file = path.join(dir, `empty-${key}`);
    await fs.writeFile(file, "");
    await expect(verifyFilmArtifacts({ ...media, [key]: file })).rejects.toThrow("non-empty file");
  });

  test(`rejects a corrupt non-empty ${key}`, async () => {
    const file = path.join(dir, `corrupt-${key}`);
    await fs.writeFile(file, "This is not a media file.");
    await expect(verifyFilmArtifacts({ ...media, [key]: file })).rejects.toThrow("cannot be decoded");
  });
}

test("rejects a directory in place of the poster", async () => {
  await expect(verifyFilmArtifacts({ ...media, poster: dir })).rejects.toThrow("non-empty file");
});

/** @implements REQ-284 @implements REQ-285 */
test("retains the encoded first frame and validates caption evidence against the video", async () => {
  await verifyScreencastArtifacts({ ...media, seconds: 3, bytes: 1, frames: 15 }, [{ start: 0, end: 2.5, frame: "caption.png" }]);
  const first = await fs.readFile(path.join(dir, "main-path.first-frame.png"));
  expect(first.subarray(1, 4).toString()).toBe("PNG");
});

test.each([
  [{ start: 0, end: 4, frame: "caption.png" }],
  [{ start: 1, end: 2, frame: "caption.png" }, { start: 1.5, end: 2.5, frame: "caption.png" }],
  [{ start: 2, end: 1, frame: "caption.png" }],
])("rejects captions outside the video timeline or overlapping cues: %j", async (...cues) => {
  await expect(verifyScreencastArtifacts({ ...media, seconds: 3, bytes: 1, frames: 15 }, cues)).rejects.toThrow("Caption timing");
});

test("rejects a recording without its caption screenshots", async () => {
  await expect(verifyScreencastArtifacts({ ...media, seconds: 3, bytes: 1, frames: 15 }, [{ start: 0, end: 2, frame: "missing.png" }])).rejects.toThrow("ENOENT");
});
