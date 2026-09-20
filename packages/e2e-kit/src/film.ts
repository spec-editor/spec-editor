/**
 * Recording a video clip straight from the scenario.
 *
 * Playwright can hand back page frames (`page.screencast`) and draw titles,
 * a cursor, and arbitrary HTML on top of them. This module turns that frame
 * stream into a finished mp4: the same run that verifies the promise
 * produces a video that's worth publishing.
 *
 * Two things that break a naive implementation (both hit for real):
 *  - frames arrive ON IMAGE CHANGE, not at a constant rate: 30-45/sec while
 *    moving, none while static. Each frame's duration is taken from its
 *    timestamp, otherwise pauses collapse and motion drifts;
 *  - the timestamp is in MILLISECONDS. Treat it as seconds and ffmpeg ends
 *    up encoding a clip that's hours long.
 *
 * And on quality, also measured: the frame arrives at EXACTLY the viewport
 * size. `deviceScaleFactor` has no effect on it, and requesting a size
 * larger than the viewport is ignored — you can't squeeze 4K out of a
 * 1440x900 window. So capture directly at the size you publish at: any
 * upscale in ffmpeg is blurry text, which is exactly what happened to the
 * first clip (captured at 1440x900, stretched to 1080p).
 *
 * Nothing here is specific to AgentsPodium — the module carries over to
 * another project as is.
 */
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import type { Page } from "@playwright/test";
import { concatList, frameDurations, jpegSize } from "./timeline.js";

const run = promisify(execFile);

export type FilmOptions = {
  /** Output file names: <name>.mp4, <name>-vertical.mp4, <name>.jpg. */
  name: string;
  outDir: string;
  /** What we capture — usually the page viewport. */
  capture?: { width: number; height: number };
  /**
   * Output frame size. Defaults to the captured size, so the clip isn't
   * stretched. Worth setting only to shrink it.
   */
  master?: { width: number; height: number };
  /** JPEG quality of the source frames, 0-100. */
  quality?: number;
  fps?: number;
  /** x264 quality threshold: lower is better and heavier. 18 keeps small text sharp. */
  crf?: number;
  /** Padding around the frame when the aspect ratio doesn't match. */
  background?: string;
  /**
   * Ceiling on a single frame's duration, in seconds. This collapses dead
   * time: while something is loading the image doesn't change, and a
   * minute of waiting turns into a pause of just this length.
   */
  maxHold?: number;
  /** How long to hold the last frame (the closing title), in seconds. */
  tailHold?: number;
  /**
   * Page zoom while capturing. The frame arrives at the viewport size, so
   * "capture bigger" only works by enlarging the page itself: 1920x1080 at
   * 1.35x zoom is the familiar ~1420 CSS-pixel layout, drawn with real
   * pixels. Text ends up both large and sharp; without zoom it's sharp but
   * small, and unreadable on a phone.
   */
  zoom?: number;
  /** Cursor and action labels overlaid on the recording. */
  actions?: boolean;
  vertical?: boolean;
};

export type FilmResult = {
  master: string;
  vertical?: string;
  poster: string;
  seconds: number;
  bytes: number;
  frames: number;
};

type Frame = { file: string; t: number };

export class Film {
  private frames: Frame[] = [];
  private posterAt: number | null = null;
  private writes: Promise<unknown>[] = [];
  private n = 0;

  private constructor(
    private readonly page: Page,
    private readonly opts: Required<Omit<FilmOptions, "capture" | "master">> & {
      capture: { width: number; height: number };
      master: { width: number; height: number };
    },
    private readonly frameDir: string,
  ) {}

  static async start(page: Page, options: FilmOptions): Promise<Film> {
    const viewport = page.viewportSize() ?? { width: 1440, height: 900 };
    const opts = {
      name: options.name,
      outDir: options.outDir,
      capture: options.capture ?? viewport,
      master: options.master ?? options.capture ?? viewport,
      quality: options.quality ?? 95,
      fps: options.fps ?? 30,
      crf: options.crf ?? 18,
      background: options.background ?? "0x0c0e16",
      zoom: options.zoom ?? 1,
      maxHold: options.maxHold ?? 1.5,
      tailHold: options.tailHold ?? 1.6,
      actions: options.actions ?? true,
      vertical: options.vertical ?? true,
    };
    const frameDir = await fs.mkdtemp(path.join(os.tmpdir(), `film-${opts.name}-`));
    await fs.mkdir(opts.outDir, { recursive: true });

    const film = new Film(page, opts, frameDir);
    if (opts.zoom !== 1) {
      /* Zoom resets on every navigation, so we apply it both to the current
         page and, ahead of time, to every page that follows. */
      const apply = (z: number) => {
        const set = () => {
          (document.documentElement.style as CSSStyleDeclaration & { zoom?: string }).zoom = String(z);
        };
        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", set);
        else set();
      };
      await page.addInitScript(apply, opts.zoom);
      await page.evaluate(apply, opts.zoom);
    }
    await page.screencast.start({
      size: opts.capture,
      quality: opts.quality,
      onFrame: ({ data, timestamp }) => {
        const file = path.join(frameDir, `f${String(film.n++).padStart(6, "0")}.jpg`);
        film.frames.push({ file, t: timestamp });
        /* We don't await the write here: onFrame runs on the page's own tick,
           and any delay slows down what we're capturing. Collect the
           promises and await them in stop(). */
        film.writes.push(fs.writeFile(file, data));
      },
    });
    if (opts.actions) {
      await page.screencast.showActions({ cursor: "pointer", duration: 700, fontSize: 22, position: "bottom-right" });
    }
    return film;
  }

  /** Chapter title: a large heading on a blurred backdrop. */
  async chapter(title: string, o: { description?: string; hold?: number } = {}): Promise<void> {
    const duration = o.hold ?? 2000;
    await this.page.screencast.showChapter(title, { description: o.description, duration });
    await this.page.waitForTimeout(duration + 300);
  }

  /**
   * Mark the current moment as the poster frame. Otherwise the frame at 40%
   * of the clip is used — which is a lottery: the first clip's poster ended
   * up being a deploy form.
   */
  poster(): void {
    this.posterAt = Math.max(0, this.frames.length - 1);
  }

  /** Arbitrary HTML overlaid on the frame: branding, a caption, a closing title. */
  async overlay(html: string, o: { hold?: number } = {}): Promise<void> {
    await this.page.screencast.showOverlay(html, o.hold ? { duration: o.hold } : undefined);
    if (o.hold) await this.page.waitForTimeout(o.hold + 200);
  }

  async stop(): Promise<FilmResult> {
    await this.page.screencast.stop();
    await Promise.all(this.writes);
    if (this.frames.length < 2) throw new Error("film: not enough frames were captured — there was nothing to record");

    /*
     * Check that we actually got the size we asked for. Playwright silently
     * falls back to its own size if screen recording is already configured
     * by something else — tracing did exactly that: 800x450 arrived instead
     * of 1920x1080, and the only way to notice was the blur in the finished
     * clip.
     */
    const got = jpegSize(await fs.readFile(this.frames[0]!.file));
    if (got && (got.width !== this.opts.capture.width || got.height !== this.opts.capture.height)) {
      throw new Error(
        `film: frames are arriving at ${got.width}x${got.height}, but ` +
          `${this.opts.capture.width}x${this.opts.capture.height} was requested. This is usually tracing ` +
          `or video enabled in the config — they have their own screen recording, and it takes priority.`,
      );
    }

    const { fps, maxHold, tailHold, master, capture, background, outDir, name, vertical, crf } = this.opts;
    const durations = frameDurations(this.frames, { fps, maxHold, tailHold });
    const list = path.join(this.frameDir, "frames.txt");
    await fs.writeFile(list, concatList(this.frames.map((f) => f.file), durations));

    const masterPath = path.join(outDir, `${name}.mp4`);
    /* Not a single extra pixel: when we capture at the same size we publish
       at, the scaling filter isn't needed at all — and it's the main source
       of blur on small text. */
    const same = capture.width === master.width && capture.height === master.height;
    const fit = same
      ? `fps=${fps}`
      : `scale=${master.width}:${master.height}:force_original_aspect_ratio=decrease:flags=lanczos,` +
        `pad=${master.width}:${master.height}:(ow-iw)/2:(oh-ih)/2:color=${background},fps=${fps}`;
    await ffmpeg(["-f", "concat", "-safe", "0", "-i", list, "-vf", fit, ...h264(crf), masterPath]);

    let verticalPath: string | undefined;
    if (vertical) {
      verticalPath = path.join(outDir, `${name}-vertical.mp4`);
      /* From the source frames, not from the finished master: re-compressing
         something already compressed is one more generation of loss for no
         reason. */
      const v = `scale=1080:-2:flags=lanczos,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=${background},fps=${fps}`;
      await ffmpeg(["-f", "concat", "-safe", "0", "-i", list, "-vf", v, ...h264(crf), verticalPath]);
    }

    const seconds = await duration(masterPath);
    /* We take the poster from a source frame rather than cutting it from the
       video: otherwise it's JPEG on top of x264 on top of JPEG — three
       generations of loss on the image people see first. */
    const posterPath = path.join(outDir, `${name}.jpg`);
    const at = this.posterAt ?? Math.floor(this.frames.length * 0.4);
    await ffmpeg(["-i", this.frames[Math.min(at, this.frames.length - 1)]!.file, "-q:v", "2", posterPath]);

    const bytes = (await fs.stat(masterPath)).size;
    await fs.rm(this.frameDir, { recursive: true, force: true });
    return { master: masterPath, vertical: verticalPath, poster: posterPath, seconds, bytes, frames: this.frames.length };
  }
}

/* No harm in preset slow: we encode for seconds, it gets watched for months. */
const h264 = (crf: number): string[] => [
  "-c:v", "libx264", "-preset", "slow", "-crf", String(crf),
  "-pix_fmt", "yuv420p", "-movflags", "+faststart",
];

async function ffmpeg(args: string[]): Promise<void> {
  try {
    await run("ffmpeg", ["-y", "-v", "error", ...args], { maxBuffer: 8 << 20 });
  } catch (e) {
    const err = e as { stderr?: string; message: string };
    throw new Error(`ffmpeg failed: ${err.stderr?.slice(-800) || err.message}`);
  }
}

async function duration(file: string): Promise<number> {
  const { stdout } = await run("ffprobe", [
    "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", file,
  ]);
  return Number(stdout.trim());
}
