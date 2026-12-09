"use client";

/**
 * @implements SCR-019
 *
 * shell/ownerInboxSection.ts — registers the shell's Owner Inbox section
 * (order 5, before Spec's 10 — see `shell/specSection.ts`): the single
 * "what is waiting for my decision right now" screen
 * (`screens/owner-inbox/OwnerInboxScreen.tsx`), reachable as its own
 * `SectionTabs` entry and as the `"inbox"` view id for
 * `?view=inbox&element=<id>` deep links.
 *
 * Registering it at the lowest order makes it the leftmost section tab
 * and — combined with `components/ViewSwitcher.tsx`'s
 * `resolveStoredViewMode`/`loadViewMode` and `shell/selection.ts`'s initial
 * state now defaulting to `"inbox"` instead of `"diagram"` — the screen the
 * owner lands on for a session with nothing persisted yet: the closest
 * this SPA has to a "post-login redirect", since the OSS shell has no auth
 * of its own.
 *
 * Called once, at module scope, from `pages/_app.tsx` — same timing
 * guarantee as `registerSpecSection()` (see that module's doc comment).
 */
import { registerSection } from "./registry";
import { OwnerInboxView } from "@/views/inbox/OwnerInboxView";

let registered = false;

export function registerOwnerInboxSection(): void {
  if (registered) return;
  registered = true;
  registerSection({
    id: "inbox",
    label: "Inbox",
    order: 5,
    caption: "Inbox — waiting on you",
    views: [
      {
        id: "inbox",
        label: "Inbox",
        tip: "Show every question, gate, blocker, and failure waiting on your decision, in one list.",
        component: OwnerInboxView,
        ownInspector: true,
        timeAxis: "run",
        mediaAxis: "text",
      },
    ],
  });
}
