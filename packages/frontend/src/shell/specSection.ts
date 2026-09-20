"use client";

/**
 * shell/specSection.ts — registers the shell's own Spec section (order
 * 10): Diagram + Trace map. Called once, at module scope, from
 * `pages/_app.tsx` — same timing guarantee as `installShellGlobal()` (see
 * that module's doc comment): registered before any Pro bundle's
 * `register(shell)` could possibly run, so Spec always sorts first
 * regardless of load timing.
 *
 * "Diagram" is deliberately NOT wired through the generic
 * `SectionView.component` mechanism: it's `pages/index.tsx`'s oldest,
 * most stateful view (aspect/diagram-type persistence, the VSCode/
 * JetBrains bridge's `postMessage` protocol, the dirty/"🔄 Update" flow,
 * deep-link handling) and splitting all of that into a standalone
 * component was judged too risky to do blind under this phase's time
 * budget — `pages/index.tsx` still special-cases `viewMode === "diagram"`
 * for its CENTER PANEL rendering, exactly as before phase 11.3a. This
 * registration exists so Diagram participates correctly in everything
 * ELSE that now runs off the registry: `SubViewTabs`' tab/tip,
 * `?view=diagram` deep-link validity, `sectionOfView`/
 * `lastOrDefaultViewForSection`, and `viewHasOwnInspector` (false — the
 * generic Element Detail panel is Diagram's only inspector, same as
 * before). Its `component` is therefore a placeholder that render path
 * never actually mounts.
 */
import { registerSection } from "./registry";
import { TraceMapView } from "@/views/TraceMapView";
import type { ViewComponentProps } from "./types";

function DiagramPlaceholder(_props: ViewComponentProps) {
  return null;
}

let registered = false;

export function registerSpecSection(): void {
  if (registered) return;
  registered = true;
  registerSection({
    id: "spec",
    label: "Spec",
    order: 10,
    caption: "Spec — elements",
    views: [
      {
        id: "diagram",
        label: "Diagram",
        tip: "Render the current aspect as a Mermaid diagram you can drill into.",
        component: DiagramPlaceholder,
        ownInspector: false,
      },
      {
        id: "trace",
        label: "Trace map",
        tip: "A health-colored graph tracing requirements to implementations, tests, and deployments.",
        component: TraceMapView,
        ownInspector: true,
      },
    ],
  });
}
