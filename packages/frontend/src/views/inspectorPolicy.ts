/**
 * inspectorPolicy — which views render the global "Element Detail" panel
 * (`pages/index.tsx`'s `panel-right`, gated on `showDetail &&
 * selectedElementId`).
 *
 * Several views (Trace map, Pipeline, Agents, Runs, Prompts, and other
 * views a plugin may register) already have their own built-in inspector
 * for the selected element/agent/run — the generic panel on top of those
 * just duplicates the same element (Pipeline) or shows something
 * unrelated eating a third of the screen (Agents). `showDetail` itself is left
 * untouched by this policy: it's still tracked while a view with its own
 * inspector is active, so the generic panel comes right back when the
 * user returns to a view (Diagram, Observability's OSS peers, ...) that
 * relies on it.
 *
 * Phase 11.3a: this used to be a hardcoded `Set<ViewMode>`; a view now
 * declares this itself via its `SectionView.ownInspector` flag
 * (`shell/types.ts`) at registration time, so a plugin view can opt in
 * without the shell maintaining a list of plugin view ids.
 */
import { findView } from "@/shell/registry";
import type { ViewMode } from "@/components/ViewSwitcher";

/** True when `mode`'s own view already renders an inspector for the
 * selected element — the generic "Element Detail" panel must not also
 * render alongside it. Unregistered/not-yet-loaded view ids default to
 * `false` (show the generic panel), same as the shell's own "diagram". */
export function viewHasOwnInspector(mode: ViewMode): boolean {
  return findView(mode)?.view.ownInspector ?? false;
}
