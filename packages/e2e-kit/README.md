# @spec-editor/e2e-kit

> Ported from AgentsPodium/packages/e2e-kit unchanged; edits happen only here.

The shared parts of our e2e suites on top of Playwright. The main thing here
is **filming**: the same walkthrough that checks a promise is written out to
an mp4 ready for publishing.

Knows nothing about AgentsPodium and is carried into another project as-is.

## Installing into a project

```bash
npm i -D file:../packages/e2e-kit           # monorepo (as here)
npm i -D github:radianceteam/e2e-kit#v1     # or a standalone repo
```

Needs Playwright ≥ 1.59 (the public `page.screencast`), ffmpeg and ffprobe on PATH.

## Filming

```ts
import { Film } from "@spec-editor/e2e-kit";

const film = await Film.start(page, { name: "tour", outDir: "artifacts/demo", zoom: 1.35 });
await film.chapter("Catalog", { description: "where a person starts" });
// …an ordinary Playwright scenario…
film.poster();                       // this frame becomes the cover
await film.overlay(`<div>…</div>`);  // the closing title card
const { master, vertical, poster, seconds } = await film.stop();
```

Output: `<name>.mp4` (window size by default, H.264, `+faststart`),
`<name>-vertical.mp4` (1080×1920 for Reels/Shorts), and `<name>.jpg`.

## Four things that break a naive implementation

All four were found on live runs, each one cost a reshoot:

1. **Frames arrive on image change**, not at a fixed rate: 30–45 per second
   while moving, none at all while static. Each frame's duration is computed
   from its own timestamp (`frameDurations`), otherwise pauses collapse and
   motion drifts.
2. **The timestamp is in milliseconds.** Mistaking it for seconds sends
   ffmpeg off to encode an hours-long clip.
3. **The frame size equals the window size.** `deviceScaleFactor` has no
   effect on it, and you can't request a frame larger than the window. Film
   directly at the publishing size: upscaling in ffmpeg is mush on small text.
4. **Someone else's screen recording outranks yours.** Playwright's own
   tracing, once enabled, already runs a screencast, and then your `size` is
   silently ignored — frames arrive at 800×450. `Film.stop()` reads the size
   from the first JPEG's header and fails with a clear error; turn tracing
   off in the filming project.

Large and crisp text at the same time comes not from upscaling but from
`zoom`: the page lays out as if on a smaller screen, but is still drawn with
the frame's real pixels.

## What's inside

- `Film` — recording, chapter titles (`chapter`), arbitrary overlays
  (`overlay`), marking the cover frame (`poster`), assembling the mp4 (`stop`).
- `frameDurations`, `concatList`, `jpegSize` — pure functions with no
  Playwright dependency; the tests run against these: `npm test` (node:test,
  no dependencies).
