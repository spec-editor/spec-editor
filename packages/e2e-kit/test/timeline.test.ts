import { test } from "node:test";
import assert from "node:assert/strict";
import { frameDurations, concatList, jpegSize } from "../src/timeline.ts";

const opts = { fps: 30, maxHold: 1.5, tailHold: 1.6 };

test("timestamps are read as milliseconds, not as seconds", () => {
  /* Frames 33ms apart is 30fps, i.e. a third of a second for ten frames.
     A bug here once sent ffmpeg off to encode a 3.3-hour-long clip. */
  const frames = Array.from({ length: 10 }, (_, i) => ({ t: i * 33 }));
  const d = frameDurations(frames, opts);
  const withoutTail = d.slice(0, -1).reduce((a, b) => a + b, 0);
  assert.ok(withoutTail > 0.29 && withoutTail < 0.31, `got ${withoutTail}s`);
});

test("dead time collapses down to the ceiling", () => {
  /* While something is loading, the image doesn't change for a minute. In
     the clip that should become a pause of maxHold, not a minute of a
     frozen screen. */
  const d = frameDurations([{ t: 0 }, { t: 60_000 }, { t: 60_100 }], opts);
  assert.equal(d[0], 1.5);
});

test("a frame is never shorter than one frame at the chosen rate", () => {
  const d = frameDurations([{ t: 0 }, { t: 1 }, { t: 2 }], opts);
  assert.ok(d[0]! >= 1 / 30);
});

test("the last frame is held longer — it carries the closing title", () => {
  const d = frameDurations([{ t: 0 }, { t: 100 }], opts);
  assert.equal(d.at(-1), 1.6);
});

test("an empty stream doesn't break the storyboard", () => {
  assert.deepEqual(frameDurations([], opts), []);
  assert.equal(concatList([], []), "");
});

test("the last file in the list is repeated — otherwise the closing title flashes by", () => {
  const list = concatList(["a.jpg", "b.jpg"], [0.5, 1.6]);
  assert.equal(list.split("\n").filter((l) => l === "file 'b.jpg'").length, 2);
  assert.ok(list.includes("duration 0.5000"));
});

test("frame size is read from the JPEG header", () => {
  /* Minimal JPEG: SOI, APP0 (16 bytes), SOF0 with 1080x1920. */
  const jpeg = new Uint8Array([
    0xff, 0xd8,
    0xff, 0xe0, 0x00, 0x10, 0x4a, 0x46, 0x49, 0x46, 0, 1, 1, 0, 0, 1, 0, 1, 0, 0,
    0xff, 0xc0, 0x00, 0x11, 0x08, 0x04, 0x38, 0x07, 0x80,
  ]);
  assert.deepEqual(jpegSize(jpeg), { width: 1920, height: 1080 });
});

test("not a JPEG — we don't make up a size", () => {
  assert.equal(jpegSize(new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])), null);
});
