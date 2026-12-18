"use client";

/**
 * shell/specSection.ts — registers the shell's own Spec section (order
 * 10): Spec (Design × Text, the element card); the Traces tile comes with the Atlas plugin (REQ-178). Called once, at module scope, from
 * `pages/_app.tsx` — same timing guarantee as `installShellGlobal()` (see
 * that module's doc comment): registered before any plugin bundle's
 * `register(shell)` could possibly run, so Spec always sorts first
 * regardless of load timing.
 *
 * "Spec" (view id `diagram`, kept as the deep-link key) is deliberately NOT wired through the generic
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
 *
 * @implements CON-099 — the one Design × Text tile (the element card) is labelled
 * "Spec"; no tile of that cell is labelled Diagram.
 *
 * @implements REQ-055 — the section/view captions and tips this registers
 * are what `SectionTabs`/`SubViewTabs` paint into the app's two navigation
 * rows, so they are read from `config/ui-presentation.json` in the one
 * declared interface language instead of being hard-coded here. Section ids
 * (`"spec"`, `"trace"`, …) stay as they are: they are persisted/deep-link
 * keys, not captions.
 *
 * @implements WID-168
 * @implements WID-168.render_module_library_catalog
 * @implements WID-169
 * @implements WID-169.render_methodology_wizard
 */
import { registerHeaderAction, registerSection } from "./registry";
import { useSelection } from "./selection";
import { TextReportView } from "@/views/TextReportView";
import { ModuleLibraryCatalogView } from "@/views/ModuleLibraryCatalogView";
import { MethodologyWizardView } from "@/views/MethodologyWizardView";
import { InteractionView } from "@/views/interaction/InteractionView";
import { uiText } from "@/config/uiPresentation";
import type { ViewComponentProps } from "./types";
import { createElement } from "react";

function DiagramPlaceholder(_props: ViewComponentProps) {
  return null;
}

// @implements WID-169
function MethodologyWizardHeaderAction() {
  const { viewMode, setViewMode } = useSelection();
  const active = viewMode === "methodology-wizard";
  return createElement(
    "button",
    {
      type: "button",
      className: `toolbar-btn${active ? " active" : ""}`,
      "data-testid": "open-methodology-wizard",
      title: uiText("navMethodologyWizardTip"),
      "aria-pressed": active,
      onClick: () => setViewMode("methodology-wizard"),
    },
    uiText("navMethodologyWizard"),
  );
}

let registered = false;

export function registerSpecSection(): void {
  if (registered) return;
  registered = true;
  registerSection({
    id: "spec",
    label: uiText("navSpec"),
    order: 10,
    caption: uiText("navSpecCaption"),
    views: [
      {
        id: "diagram",
        label: uiText("navSpecView"),
        tip: uiText("navSpecViewTip"),
        component: DiagramPlaceholder,
        ownInspector: false,
        timeAxis: "design",
        mediaAxis: "text",
      },
      {
        id: "report",
        label: "Report",
        tip: "Text report: a collapsible table of aspects, parents and elements with status, delivery, defects and coverage.",
        component: TextReportView,
        ownInspector: false,
        timeAxis: "design",
        mediaAxis: "text",
      },
      {
        id: "catalog",
        label: uiText("navCatalog"),
        tip: uiText("navCatalogTip"),
        component: ModuleLibraryCatalogView,
        ownInspector: true,
        timeAxis: "design",
        mediaAxis: "text",
      },
      {
        id: "methodology-wizard",
        label: uiText("navMethodologyWizard"),
        tip: uiText("navMethodologyWizardTip"),
        component: MethodologyWizardView,
        ownInspector: true,
        timeAxis: "design",
        mediaAxis: "text",
        inMenu: false,
      },
      {
        id: "interaction",
        label: uiText("navInteraction"),
        tip: uiText("navInteractionTip"),
        component: InteractionView,
        ownInspector: false,
        timeAxis: "design",
        mediaAxis: "dynamic",
      },
    ],
  });
  registerHeaderAction(MethodologyWizardHeaderAction);
}
