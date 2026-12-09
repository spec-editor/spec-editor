"use client";

/**
 * @implements SCR-020
 *
 * shell/workspaceSection.ts — registers the shell's Workspace section: the
 * tablet "single window" screen (`views/workspace/WorkspaceView.tsx`),
 * reachable as its own `SectionTabs` entry and as the `"workspace"` view id
 * for `?view=workspace&tab=<...>` deep links (`routing/deeplink.ts`
 * already trusts any `?view=` value through unvalidated — see that
 * module's doc comment — so no change was needed there for this id to
 * resolve).
 *
 * Called once, at module scope, from `pages/_app.tsx` — same timing
 * guarantee as `registerSpecSection()`/`registerOwnerInboxSection()` (see
 * those modules' doc comments).
 */
import { registerSection } from "./registry";
import { WorkspaceView } from "@/views/workspace/WorkspaceView";

let registered = false;

export function registerWorkspaceSection(): void {
  if (registered) return;
  registered = true;
  registerSection({
    id: "workspace",
    label: "Workspace",
    order: 15,
    caption: "Workspace — stand, files, agents, remote in one window",
    views: [
      {
        id: "workspace",
        label: "Workspace",
        tip: "One tabbed window for the product stand, logs/e2e files, agent activity, and Remote Control.",
        component: WorkspaceView,
        ownInspector: true,
        timeAxis: "run",
        mediaAxis: "text",
      },
    ],
  });
}
