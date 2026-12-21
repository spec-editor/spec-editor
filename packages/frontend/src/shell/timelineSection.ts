"use client";

/**
 * @implements SCR-010
 * @implements WID-171
 * @implements WID-171.render_queues_incoming_panel
 *
 * shell/timelineSection.ts — registers the Timeline section (order 17) with
 * the element lifecycle view. The Agents tab (design × dynamic, SCR-010) is the
 * core Timeline, registered under the view id `"timeline"`; the plugin does
 * not register that id.
 *
 * Called once, at module scope, from `pages/_app.tsx` — same timing
 * guarantee as `registerSpecSection()`/`registerOwnerInboxSection()` (see
 * those modules' doc comments).
 */
import { RunInteractionView } from "@/views/interaction/InteractionView";
import { uiText } from "@/config/uiPresentation";
import { getRegisteredSections, registerSection } from "./registry";
import { AgentsTimelineView } from "@/views/AgentsTimelineView";
import { EventGraphView } from "@/views/EventGraphView";
import { DeliveryTabView } from "@/views/board/DeliveryTabView";
import { QUEUES_INCOMING_VIEW_ID, QueuesIncomingPanel } from "@/views/board/QueuesIncomingPanel";
import { RunImageView } from "@/views/RunImageView";
import { ProfileFlameGraphView } from "@/views/ProfileFlameGraphView";

let registered = false;

// @implements WID-171
// @implements WID-171.render_queues_incoming_panel
export function registerTimelineSection(): void {
  const existing = getRegisteredSections().find((s) => s.id === "timeline");
  if (registered && existing && existing.views.length > 0) return;
  registered = true;
  registerSection({
    id: "timeline",
    label: "Timeline",
    order: 17,
    caption: "Timeline — agent runs over time",
    views: [
      // Run × image, tab «Trace» (view id lifecycle); it never shows the WID-089 strip (design × dynamic, tab «Delivery» only).
      // @implements REQ-178 @implements REQ-180 — retain the old TraceMapView
      // through RunImageView only for Run × image until Atlas run views exist.
      // Design × Graph uses embedded Atlas for both view=trace and view=atlas.
      // See docs/ARCHITECTURE.md#old-trace-map-tracemapview.
      {
        id: "lifecycle",
        label: uiText("viewLabelTrace"),
        tip: "Show the selected element's stages from analysis to release, with gate decisions.",
        component: RunImageView,
        ownInspector: true,
        timeAxis: "run",
        mediaAxis: "image",
      },
      // @implements WID-099 — run × image, tab «Interaction».
      {
        id: "run-interaction",
        label: "Interaction",
        tip: "Interaction diagram of the steps that happened in the event log inside the window.",
        component: RunInteractionView,
        ownInspector: false,
        timeAxis: "run",
        mediaAxis: "image",
      },
      // @implements SCR-010 — design × dynamic, tab «Agents».
      // @implements COM-669 — the one view registered under id `timeline`.
      {
        id: "timeline",
        label: "Agents",
        tip: "Lanes of agent runs by role over the chosen window.",
        component: AgentsTimelineView,
        ownInspector: true,
        timeAxis: "design",
        mediaAxis: "dynamic",
      },
      // @implements WID-084 — design × dynamic, tab «Delivery».
      {
        id: "delivery",
        label: "Delivery",
        tip: "Where every element in flight is now, by lane; narrowed to the selected element's subtree.",
        component: DeliveryTabView,
        ownInspector: false,
        timeAxis: "design",
        mediaAxis: "dynamic",
      },
      // @implements WID-100 — run × dynamic, the graph of operation events.
      // @implements COM-1492 — registered first, so run × dynamic opens the event graph by default.
      {
        id: "run-events",
        label: "Events",
        tip: "Graph of operation events per time bin in the window, split by level.",
        component: EventGraphView,
        ownInspector: false,
        timeAxis: "run",
        mediaAxis: "dynamic",
      },
      {
        id: "run-profile",
        label: uiText("viewLabelProfiler"),
        tip: "Capture, inspect, search, and compare runtime profiles.",
        component: ProfileFlameGraphView,
        ownInspector: false,
        timeAxis: "run",
        mediaAxis: "dynamic",
      },
      // @implements WID-171 — run × dynamic, tab «Queues»: role queues and incoming backlog side by side.
      // @implements WID-171.render_queues_incoming_panel
      {
        id: QUEUES_INCOMING_VIEW_ID,
        label: uiText("viewLabelQueues"),
        tip: "Live per-role queue and slot counts alongside the categorized incoming draft-source backlog.",
        component: QueuesIncomingPanel,
        ownInspector: true,
        timeAxis: "run",
        mediaAxis: "dynamic",
      },
    ],
  });
}
