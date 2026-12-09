import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { frameDurations, type FrameStamp, type TimelineOptions } from "@spec-editor/e2e-kit";

const run = promisify(execFile);

/** Time in Film's MP4 of the wall-clock moment `wallMs` (epoch ms, like the frame stamps).
 * Film holds every captured frame for at least one output frame, so bursts of fast
 * frames stretch the video against the wall clock: a caption timed by `Date.now()`
 * drifts into the next step's outline (SRC-BUG-1189).
 * @implements REQ-284 @implements REQ-285
 */
export function videoSeconds(frames: FrameStamp[], wallMs: number, timeline: TimelineOptions): number {
  const durations = frameDurations(frames, timeline);
  let at = 0;
  for (let i = 0; i < frames.length; i++) {
    const next = frames[i + 1]?.t;
    if (next === undefined || wallMs < next) return at + Math.min(Math.max(0, wallMs - frames[i]!.t) / 1000, durations[i]!);
    at += durations[i]!;
  }
  return at;
}

/** Colour of the page-owned click outline (film-presentation.ts), as RGB. */
const OUTLINE = [232, 121, 0] as const;
/** Per-channel match window. The Traces chart's orange segments (#f28e2b, blue 43) sit just
 * outside 40, so encoding noise counted thousands of them as outline (REQ-284#AC-5); the
 * outline itself encodes within 5 of its colour.
 */
const TOLERANCE = 24;

/** Number of click-outline coloured pixels in the frame at `seconds`
 * (negative: measured back from the end of the video, i.e. the last frame).
 * @implements REQ-284 @implements REQ-285
 */
export async function outlinePixels(video: string, seconds: number): Promise<number> {
  const seek = seconds < 0 ? ["-sseof", String(seconds)] : ["-ss", String(seconds)];
  const { stdout } = await run("ffmpeg", [
    "-nostdin", "-v", "error", ...seek, "-i", video,
    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
  ], { encoding: "buffer", maxBuffer: 256 * 1024 * 1024, timeout: 60_000 });
  let count = 0;
  for (let i = 0; i + 2 < stdout.length; i += 3) {
    if (Math.abs(stdout[i] - OUTLINE[0]) < TOLERANCE && Math.abs(stdout[i + 1] - OUTLINE[1]) < TOLERANCE && Math.abs(stdout[i + 2] - OUTLINE[2]) < TOLERANCE) count++;
  }
  return count;
}
