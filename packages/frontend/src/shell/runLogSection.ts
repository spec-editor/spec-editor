"use client";

/**
 * @implements CON-115
 *
 * shell/runLogSection.ts — registers the event log (WID-101) as the first view
 * of the run × text pair (order 12, ahead of Workspace), so
 * `?time=run&media=text` opens the log and not Workspace. `pages/index.tsx`
 * renders the pair's own content (the log, or the selected element's run-time
 * text) for this view id.
 *
 * Called once, at module scope, from `pages/_app.tsx` — same timing
 * guarantee as `registerSpecSection()`/`registerOwnerInboxSection()` (see
 * those modules' doc comments).
 */
import { createElement } from "react";
import { registerSection } from "./registry";
import { RunTextLog } from "@/views/element/RunTextLog";

/** The whole-system log; the view props carry nothing the log reads. */
function RunLogView() {
  return createElement(RunTextLog);
}

let registered = false;

export function registerRunLogSection(): void {
  if (registered) return;
  registered = true;
  registerSection({
    id: "run-log",
    label: "Log",
    order: 12,
    caption: "Log — operation events",
    views: [
      {
        id: "run-log",
        label: "Log",
        tip: "Log of operation events in the window, one line per event, newest at the bottom.",
        component: RunLogView,
        ownInspector: true,
        timeAxis: "run",
        mediaAxis: "text",
      },
    ],
  });
}
