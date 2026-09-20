/**
 * The pure parts of recording: turning a frame stream into a storyboard and
 * reading a JPEG's size. Kept separate from Playwright, because this is
 * exactly where the two bugs live that cost us a blurry clip and a
 * three-hour encode — and things like that should be checked by a test, not
 * by eye.
 */

export type FrameStamp = { t: number };

export type TimelineOptions = {
  /** Output frames per second. */
  fps: number;
  /** Ceiling on a frame's duration, in seconds: this collapses dead time. */
  maxHold: number;
  /** How long to hold the last frame — usually the closing title. */
  tailHold: number;
};

/**
 * Each frame's duration, in seconds.
 *
 * Frames arrive on image change, not at a constant rate, and their
 * timestamp is in MILLISECONDS. Treat it as seconds and you get a clip a
 * thousand times too long; give every frame the same duration and you get
 * collapsed pauses and stretched-out motion.
 */
export function frameDurations(frames: FrameStamp[], o: TimelineOptions): number[] {
  if (frames.length === 0) return [];
  const min = 1 / o.fps;
  return frames.map((frame, i) => {
    const next = frames[i + 1]?.t;
    if (next === undefined) return o.tailHold;
    const seconds = (next - frame.t) / 1000;
    return Math.min(Math.max(seconds, min), o.maxHold);
  });
}

/** Lines for ffmpeg's concat demuxer: file, duration, and a repeat of the last one. */
export function concatList(files: string[], durations: number[]): string {
  const lines: string[] = [];
  files.forEach((file, i) => {
    lines.push(`file '${file}'`, `duration ${(durations[i] ?? 0).toFixed(4)}`);
  });
  /* The last file is repeated: otherwise concat ignores the final frame's
     duration, and the closing title flashes by instead of holding. */
  if (files.length) lines.push(`file '${files[files.length - 1]}'`);
  return lines.join("\n");
}

/**
 * Frame size read straight from the JPEG header.
 *
 * Not just for show: Playwright silently returns its own size if screen
 * recording is already configured by tracing, and the only way to notice
 * the swap is to look at the frame itself.
 */
export function jpegSize(buf: Uint8Array): { width: number; height: number } | null {
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  let i = 2;
  /* Bytes up to i+8 (width) are needed, so that's exactly what we check,
     not "length minus nine": on a short file that bound cut parsing short
     before reaching the marker itself. */
  while (i + 9 <= buf.length) {
    if (buf[i] !== 0xff) {
      i += 1;
      continue;
    }
    const marker = buf[i + 1]!;
    /* SOF0…SOF15, except for markers without frame dimensions (C4, C8, CC). */
    if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
      return { height: view.getUint16(i + 5), width: view.getUint16(i + 7) };
    }
    i += 2 + view.getUint16(i + 2);
  }
  return null;
}
