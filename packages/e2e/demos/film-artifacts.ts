import { execFile } from "node:child_process";
import fs from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";
import type { FilmResult } from "@spec-editor/e2e-kit";

const run = promisify(execFile);

/**
 * A successful release recording must leave both media files in the run
 * folder, with a video stream that can be decoded from beginning to end.
 * File size and container duration alone do not prove the MP4 plays.
 *
 * @implements REQ-200
 */
export async function verifyFilmArtifacts(result: Pick<FilmResult, "master" | "poster">): Promise<void> {
  for (const [kind, file] of [["video", result.master], ["poster", result.poster]] as const) {
    const stat = await fs.stat(file);
    if (!stat.isFile() || stat.size === 0) {
      throw new Error(`release demo ${kind} must be a non-empty file: ${file}`);
    }
    try {
      await run("ffmpeg", [
        "-nostdin", "-v", "error", "-xerror", "-i", file,
        "-map", "0:v:0", "-f", "null", "-",
      ], { timeout: 30_000 });
    } catch (cause) {
      throw new Error(`release demo ${kind} cannot be decoded: ${file}`, { cause });
    }
  }
}

/** Keep reviewable frames beside the encoded video, including its first frame.
 * Cue bounds are checked against the MP4's measured duration.
 * @implements REQ-284 @implements REQ-285
 */
export async function verifyScreencastArtifacts(result: FilmResult, cues: readonly { start: number; end: number; frame: string }[]): Promise<void> {
  await verifyFilmArtifacts(result);
  if (result.seconds <= 2 || result.seconds >= 180 || cues.length === 0) throw new Error("Invalid screencast duration or missing captions");
  let previousEnd = 0;
  for (const cue of cues) {
    if (cue.start < previousEnd || cue.end <= cue.start || cue.end > result.seconds) throw new Error("Caption timing falls outside the recorded video");
    previousEnd = cue.end;
    const frame = path.join(path.dirname(result.master), cue.frame);
    const stat = await fs.stat(frame);
    if (!stat.isFile() || stat.size === 0) throw new Error(`Missing caption frame: ${frame}`);
  }
  await run("ffmpeg", ["-nostdin", "-y", "-v", "error", "-i", result.master, "-frames:v", "1", result.master.replace(/\.mp4$/, ".first-frame.png")], { timeout: 30_000 });
}
