"use client";

/**
 * @implements SCR-020
 * @implements REQ-055
 * @implements REQ-403 — panel sizing and readable desktop labels are in globals.css.
 *
 * Workspace — the tablet "single window" screen: one deep-linkable place
 * (`?view=workspace&tab=<stand|files|agents|remote>`, SRC-BUG-064) that
 * tabs between four panels instead of navigating across the regular
 * Spec/Agents/Ops sections. Registered as the `"workspace"` view by
 * `shell/workspaceSection.ts`, so it reaches the DOM the same way every
 * other registered view does — through `pages/index.tsx`'s `?view=`
 * deep-link handling (`routing/deeplink.ts`) and `ActiveViewComponent`.
 *
 * The active tab lives in its own `?tab=` param (`workspaceUrl.ts`),
 * independent of the app's `?view=` — switching tabs here never touches
 * `viewMode`, and a browser Back press restores the previous tab without
 * leaving this screen (`useWorkspaceTabUrlState`'s `pushState`/`popstate`
 * handling).
 *
 * Panel *content*: the stand tab renders `StandPanel` (WID-065, its own
 * module — env selection/iframe/empty-state). The remote tab renders
 * `RemoteControlPanel` (WID-068 — link/QR onto the active Remote Control
 * session). The files tab renders `FilesPanel` (WID-066 — logs/e2e tree,
 * text viewer, embedded video player). The agents tab (WID-067) already
 * renders `AgentsLog` (`components/Agents/Log.tsx`), the same reusable log
 * component the Agents section's own inspector uses.
 *
 * Tablet layout (SCR-020, SRC-BUG-064): at a ≥768 CSS px viewport, the
 * panels area shows two panels side by side — the active ("primary") tab
 * plus the next tab in `WORKSPACE_TABS` order ("secondary"), a fixed,
 * deterministic pairing so the companion panel never depends on navigation
 * history. Below 768px only the primary panel is even mounted (not just
 * CSS-hidden), so a phone-width viewport never pays for a second iframe/SSE
 * subscription it can't show; `useIsTabletViewport`'s `matchMedia` listener
 * keeps that decision in sync with viewport/orientation changes, and
 * `globals.css`'s `@media (min-width: 768px)` block arranges the two panels
 * once they're in the DOM. `useWorkspaceSwipe` (`workspaceSwipe.ts`) wires a
 * horizontal swipe over `.workspace-panels` to the same `setActiveTab` the
 * tab buttons use, so both land on the same URL update / Back behavior.
 */
import { useEffect, useRef, useState } from "react";
import { AgentsLog } from "@/components/Agents/Log";
import { useCapabilityFeature } from "@/shell/capabilities";
import type { ViewComponentProps } from "@/shell/types";
import { FilesPanel } from "./FilesPanel";
import { RemoteControlPanel } from "./RemoteControlPanel";
import { StandPanel } from "./StandPanel";
import { useWorkspaceSwipe } from "./workspaceSwipe";
import { WORKSPACE_TABS, useWorkspaceTabUrlState, type WorkspaceTab } from "./workspaceUrl";
import { uiText } from "@/config/uiPresentation";

const TAB_LABELS: Record<WorkspaceTab, string> = {
  stand: uiText("workspaceStand"),
  files: uiText("workspaceFiles"),
  agents: uiText("workspaceAgents"),
  remote: uiText("workspaceRemote"),
};

const TABLET_MEDIA_QUERY = "(min-width: 768px)";

/** Tracks whether the viewport currently matches the SCR-020 tablet
 * breakpoint (≥768 CSS px), starting from `false` (mobile-first) so server
 * rendering never assumes a `window` is present. */
function useIsTabletViewport(): boolean {
  const [isTablet, setIsTablet] = useState(false);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(TABLET_MEDIA_QUERY);
    setIsTablet(mql.matches);
    const onChange = () => setIsTablet(mql.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, []);

  return isTablet;
}

function renderTabPanel(tab: WorkspaceTab, slotClassName: string) {
  switch (tab) {
    case "stand":
      return (
        <div className={`workspace-panel ${slotClassName}`}>
          <StandPanel />
        </div>
      );
    case "files":
      return (
        <div className={`workspace-panel ${slotClassName}`}>
          <FilesPanel />
        </div>
      );
    case "agents":
      return (
        <div className={`workspace-panel ${slotClassName}`} data-testid="workspace-panel-agents">
          <AgentsLog />
        </div>
      );
    case "remote":
      return (
        <div className={`workspace-panel ${slotClassName}`} data-testid="workspace-panel-remote">
          <RemoteControlPanel />
        </div>
      );
  }
}

export function WorkspaceView(_props: ViewComponentProps) {
  const tabletUiEnabled = useCapabilityFeature("tablet-ui", true);
  const [activeTab, setActiveTab] = useWorkspaceTabUrlState();
  const isTabletViewport = useIsTabletViewport();
  const panelsRef = useRef<HTMLDivElement>(null);

  const activeIndex = WORKSPACE_TABS.indexOf(activeTab);
  const secondaryTab = WORKSPACE_TABS[(activeIndex + 1) % WORKSPACE_TABS.length];

  useWorkspaceSwipe(panelsRef, (direction) => {
    if (!tabletUiEnabled) return;
    const nextIndex = (activeIndex + direction + WORKSPACE_TABS.length) % WORKSPACE_TABS.length;
    setActiveTab(WORKSPACE_TABS[nextIndex]);
  });

  if (!tabletUiEnabled) {
    return (
      <div className="workspace-view workspace-paid-gate" data-testid="workspace-paid-gate" data-spec-id="SCR-020">
        <h2>Tablet Workspace</h2>
        <p>Tablet multi-panel Workspace mode is available in paid Spec Editor editions.</p>
      </div>
    );
  }

  return (
    <div className="workspace-view" data-testid="view-workspace" data-spec-id="SCR-020">
      <p data-testid="workspace-purpose">{uiText("emptyWorkspace")}</p>
      <div className="workspace-tabs" role="tablist" data-testid="workspace-tabs">
        {WORKSPACE_TABS.map((tab) => (
          <button
            key={tab}
            type="button"
            role="tab"
            aria-selected={activeTab === tab}
            className={`workspace-tab ${activeTab === tab ? "active" : ""}`}
            onClick={() => setActiveTab(tab)}
            data-testid={`workspace-tab-${tab}`}
          >
            {TAB_LABELS[tab]}
          </button>
        ))}
      </div>
      <div className="workspace-panels" data-testid="workspace-panels" ref={panelsRef}>
        {renderTabPanel(activeTab, "workspace-panel-primary")}
        {isTabletViewport && renderTabPanel(secondaryTab, "workspace-panel-secondary")}
      </div>
    </div>
  );
}
