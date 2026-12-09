import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";

/** A screencast of the release demo: its mp4 and captions sit in the run folder. */
export interface GalleryVideo { name: string; title: string }

export interface GalleryRecording {
  warmupCompletedAt: number;
  recordedAt: number;
  seconds: number;
  video: string;
  captions: string;
  videoSha256: string;
  captionsSha256: string;
}

/**
 * The release videos in gallery order: the two screencasts, each with its
 * captions file beside the mp4. No separate model-browsing film is listed.
 *
 * @implements REQ-200
 * @implements REQ-284
 * @implements REQ-285
 * @implements REQ-286
 */
export const GALLERY_VIDEOS: readonly GalleryVideo[] = [
  { name: "main-path", title: "Screencast 1: the main path, from aspect diagrams to wording and code" },
  { name: "traceability", title: "Screencast 2: reading traceability gaps" },
];

/** A gallery entry must identify the current warmed-up recording, rather than
 * a video/captions pair left behind by an earlier or failed attempt.
 * @implements REQ-286
 */
export function readGalleryRecording(run: string, name: string): GalleryRecording {
  const recording: GalleryRecording = JSON.parse(fs.readFileSync(path.join(run, `${name}.recording.json`), "utf8"));
  const runStartedAt = Math.floor(fs.statSync(run).birthtimeMs);
  const digest = (file: string) => createHash("sha256").update(fs.readFileSync(path.join(run, file))).digest("hex");
  if (!(recording.warmupCompletedAt > 0 && recording.recordedAt >= recording.warmupCompletedAt)
    || recording.warmupCompletedAt < runStartedAt
    || !(recording.seconds > 2 && recording.seconds < 180)
    || recording.video !== `${name}.mp4` || recording.captions !== `${name}.captions.vtt`
    || digest(`${name}.mp4`) !== recording.videoSha256 || digest(`${name}.captions.vtt`) !== recording.captionsSha256) {
    throw new Error(`Gallery requires the latest verified warm-up recording: ${name}`);
  }
  return recording;
}

/**
 * Writes `<run>/gallery/index.html`, the release gallery page: the stable
 * screenshots found in the folder, then the videos with a captions link for
 * each screencast. Paths are relative to the page (`../<name>.mp4`). The
 * matching `videos.json` listing identifies the run and verified media hashes.
 *
 * @implements REQ-201
 * @implements REQ-284
 * @implements REQ-285
 * @implements REQ-286
 */
export function writeGalleryPage(run: string): string {
  const dir = path.join(run, "gallery");
  fs.mkdirSync(dir, { recursive: true });
  const shots = fs.readdirSync(dir).filter((f) => /^(design|run)-(text|image|dynamic)-(light|dark)\.png$/.test(f)).sort();
  const entries = GALLERY_VIDEOS.filter(v => fs.existsSync(path.join(run, `${v.name}.mp4`))
    && fs.existsSync(path.join(run, `${v.name}.recording.json`))).map(v => {
      const { warmupCompletedAt, recordedAt, seconds, videoSha256, captionsSha256 } = readGalleryRecording(run, v.name);
      return { ...v, warmupCompletedAt, recordedAt, seconds, videoSha256, captionsSha256,
        video: `../${v.name}.mp4`, captions: `../${v.name}.captions.vtt` };
    });
  const videos = entries.map((v) => {
    return `<li data-gallery-video="${v.name}" data-recorded-at="${v.recordedAt}"><h3>${v.title}</h3>` +
    `<video controls preload="metadata" src="${v.video}">` +
    `<track kind="captions" src="${v.captions}" srclang="en" label="Captions" default>` +
    `</video> <a href="${v.video}">${v.name}.mp4</a>` +
    ` <a href="${v.captions}">${v.name}.captions.vtt</a>` +
    `</li>`;
  }).join("\n");
  const images = shots.map((f) => `<li><img src="${f}" alt="${f}" width="480"></li>`).join("\n");
  const html = `<!doctype html>\n<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>spec-editor release gallery</title>\n` +
    `<style>body{font:16px/1.5 system-ui;max-width:1200px;margin:32px auto;padding:0 24px}video{display:block;width:100%;max-height:640px}li{margin-bottom:32px}a{margin-right:16px}</style>\n` +
    `<h1>Release gallery</h1>\n<h2>Videos</h2>\n<ul>\n${videos}\n</ul>\n<h2>Screenshots</h2>\n<ul>\n${images}\n</ul>\n</html>\n`;
  const file = path.join(dir, "index.html");
  fs.writeFileSync(file, html);
  fs.writeFileSync(path.join(dir, "videos.json"), JSON.stringify({ runFolder: path.resolve(run), videos: entries }, null, 2) + "\n");
  return file;
}
