"use client";

/**
 * @implements SCR-010
 * @implements HLS-012
 *
 * Timeline — the multi-lane time scale of a delivery's operational life.
 * This file is the SCREEN: the frame and nothing else. It renders the time
 * axis, the lane-area frame, the legend and the time-window switcher and the
 * explicit empty state. Every behaviour below that is a child widget it
 * composes, never reimplements:
 *
 *  - item time resolution (WID-037) — NOT computed here. The screen takes
 *    already-resolved agent-run capsules from the caller; an item without a
 *    start time is not a timeline item and there is no "No time" bucket.
 *  - band layout (WID-038) — `TimelineCapsules`, given the live scale.
 *  - density control (WID-039) — `TimelineDensityLayer`, given the labels
 *    and occupied spans of the same items.
 *  - timeline navigation (WID-040) — `TimelineAxis` + `TimelineLanes`
 *    (wheel-zoom/drag-pan/double-click-fit/brush) + `TimelineRangeChips`
 *    (the 24h/7d/30d/All presets of the window switcher).
 *  - detail panel (WID-041) — `useTimelineElementDetails` drives the hover
 *    card and the pinned panel; the marker props it returns are handed to
 *    the band-layout widget through `capsuleProps` so a capsule opens the
 *    panel without this screen knowing anything about hover timing or pin
 *    state.
 *
 * The one piece of state the screen owns is the visible window (`domain`),
 * because it is what every child reads and none of them owns: chips, wheel
 * zoom, brush and cluster-expand all report a new domain through the same
 * `onViewportChange` contract, and the screen re-renders the axis, the
 * lanes and the density layer from it.
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type HTMLAttributes,
  type ReactNode,
} from "react";
import { ViewLegend } from "@/components/ViewLegend";
import { EmptyState, NoObservationsState } from "@/components/ui";
import { TimelineAxis } from "@/views/timeline/TimelineAxis";
import {
  TimelineCapsules,
  type TimelineAgentRunCapsule,
  type TimelineDeployCapsule,
  type TimelineIncidentCapsule,
} from "@/views/timeline/TimelineCapsules";
import { TimelineDensityLayer } from "@/views/timeline/TimelineDensityLayer";
import { TimelineDetailsCard } from "@/views/timeline/TimelineDetailsCard";
import { TimelineDetailsPanel } from "@/views/timeline/TimelineDetailsPanel";
import { TimelineLanes } from "@/views/timeline/TimelineLanes";
import { TimelineRangeChips } from "@/views/timeline/TimelineRangeChips";
import { standStaleness } from "@/views/timeline/standStaleness";
import { timelineLegendKeys } from "@/views/timeline/legendKeys";
import { clusterTimelineLabels, type TimelineLabelInput } from "@/views/timeline/labelClustering";
import type { TimelineIdleSpanInput } from "@/views/timeline/idleGaps";
import { incidentDataEnd } from "@/views/timeline/incidentSpan";
import { createScaleMapping } from "@/views/timeline/scaleMapping";
import type { TimelineElementDetails } from "@/views/timeline/timelineDetails";
import { useTimelineElementDetails } from "@/views/timeline/useTimelineElementDetails";
import { fitDomain, type Domain } from "@/views/timeline/viewportInteractions";
import { uiText } from "@/config/uiPresentation";
import { RightDetailPanel } from "@/layout/RightDetailPanel";

export type {
  TimelineAgentRunCapsule,
  TimelineDeployCapsule,
  TimelineIncidentCapsule,
} from "@/views/timeline/TimelineCapsules";
import { formatWhen } from "@/views/board/DeliveryColumns";
export type { TimelineElementDetails } from "@/views/timeline/timelineDetails";

/** Everything the time-resolution widget resolved, in the shape the band
 * layout consumes — the slot contract between WID-037 and this screen. */
export interface TimelineResolvedItems {
  deploys?: readonly TimelineDeployCapsule[];
  incidents?: readonly TimelineIncidentCapsule[];
  agentRuns?: readonly TimelineAgentRunCapsule[];
}

export interface TimelineScreenProps extends TimelineResolvedItems {
  /** Full data range the window switcher/fit work against. Defaults to the
   * span of the resolved items. */
  fullStart?: number;
  fullEnd?: number;
  /** Plot width in px; measured from the plot area when omitted. */
  width?: number;
  /** Height of the interactive lane area, in px. */
  lanesHeight?: number;
  /** Idle-gap threshold handed to the density widget (default 30 min). */
  idleThresholdMs?: number;
  environmentOrder?: readonly string[];
  sourceOrder?: readonly string[];
  roleOrder?: readonly string[];
  /** Extra content of an agent-role lane's header, by role (WID-160). */
  roleLaneHeader?: (role: string) => ReactNode;
  /** Drag draws a window instead of panning — the brush half of WID-040. */
  brushMode?: boolean;
  /** Detail fields for a placed item, by id — the input the detail-panel
   * widget renders. An item without details gets no hover card or panel. */
  detailsOf?: (id: string) => TimelineElementDetails | null;
  /** "Now", ms epoch — how far a still-open incident's segment runs. Defaults
   * to the wall clock; a test pins it. */
  now?: number;
  className?: string;
  /** The current observation window (`?window=`, COM-510) — when nothing
   * placed on the timeline, this labels the empty state with the reason
   * ("no observations for the window") instead of the generic "nothing has a
   * resolvable time" message. Omitted callers (e.g. tests exercising the
   * band layout in isolation) keep the older generic message. */
  observationWindow?: string;
  /** Selected window key (24h|7d|30d|all) and its setter — the chips write it to `?window=`. */
  windowKey?: string;
  onWindowChange?: (window: string) => void;
  /** ms epoch of the last task closure — the reference the stand's last
   * successful deploy is compared with (REQ-045). */
  lastTaskClosedAt?: number;
  /** ms epoch since which deploy has not passed (first failure after the last
   * success), shown in the stale-stand warning when known. */
  deployBrokenSince?: number;
  /** Opens the Before/After view (SCR-017) scoped to one deployment and its
   * environment (HLS-012 / DS-002). Without it deploy entries are not links. */
  onOpenDeployment?: (target: { id: string; environment: string }) => void;
  /** Extra content for the pinned details panel of one item — the run
   * details (log, changes, cost, model) of a clicked run capsule. */
  pinnedExtra?: (details: TimelineElementDetails) => ReactNode;
}

/** Plot width used until the plot area has been measured (and in
 * environments without `ResizeObserver`, e.g. a jsdom test). */
const FALLBACK_WIDTH_PX = 960;
const LANES_HEIGHT_PX_DEFAULT = 320;
/** Rough per-character label width used to hand the density widget a box to
 * cluster; it only needs the relative sizes right. */
const LABEL_CHAR_WIDTH_PX = 6;

function labelWidthPx(label: string): number {
  return Math.max(label.length * LABEL_CHAR_WIDTH_PX, LABEL_CHAR_WIDTH_PX);
}

export function TimelineScreen({
  deploys = [],
  incidents = [],
  agentRuns = [],
  fullStart,
  fullEnd,
  width,
  lanesHeight = LANES_HEIGHT_PX_DEFAULT,
  idleThresholdMs,
  environmentOrder,
  sourceOrder,
  roleOrder,
  roleLaneHeader,
  brushMode,
  detailsOf,
  now: nowProp,
  className,
  observationWindow,
  windowKey,
  onWindowChange,
  lastTaskClosedAt,
  deployBrokenSince,
  onOpenDeployment,
  pinnedExtra,
}: TimelineScreenProps) {
  const placedCount = deploys.length + incidents.length + agentRuns.length;

  // REQ-045: board-level warning, visible without opening the inspector.
  const staleness = standStaleness({
    lastDeployAt: deploys.length ? Math.max(...deploys.map((d) => d.end)) : undefined,
    lastClosureAt: lastTaskClosedAt,
    brokenSince: deployBrokenSince,
  });

  // One "now" for the whole render pass, frozen per mount: an open incident's
  // segment, the data range it stretches and the legend must agree on it.
  const now = useMemo(() => nowProp ?? Date.now(), [nowProp]);

  // Occupied intervals, in one list: the density widget's idle-gap input,
  // and the fallback for the full data range. A still-open incident occupies
  // the axis up to `now` (incidentSpan.ts) — otherwise the data range would
  // end at its open time and the window could not reach the segment's
  // right-hand end at all.
  const spans = useMemo<TimelineIdleSpanInput[]>(
    () => [
      ...deploys.map((d) => ({ start: d.start, end: d.end })),
      ...incidents.map((i) => ({ start: i.start, end: incidentDataEnd(i, now) })),
      ...agentRuns.map((r) => ({ start: r.start, end: r.end })),
    ],
    [deploys, incidents, agentRuns, now],
  );

  const labels = useMemo<TimelineLabelInput[]>(
    () => [
      ...deploys.map((d) => ({ id: d.id, time: d.start, labelWidth: labelWidthPx(d.version) })),
      ...incidents.map((i) => ({ id: i.id, time: i.start, labelWidth: labelWidthPx(i.label) })),
      ...agentRuns.map((r) => ({ id: r.id, time: r.start, labelWidth: labelWidthPx(r.label) })),
    ],
    [deploys, incidents, agentRuns],
  );

  const full = useMemo(() => {
    const start = fullStart ?? (spans.length ? Math.min(...spans.map((s) => s.start)) : 0);
    const end = fullEnd ?? (spans.length ? Math.max(...spans.map((s) => s.end)) : 0);
    return { start, end };
  }, [fullStart, fullEnd, spans]);

  // The visible window. `null` means "not moved yet", i.e. fit to the data;
  // a new data range therefore re-fits rather than stranding the user in a
  // window the new data does not reach.
  const [domain, setDomain] = useState<Domain | null>(null);
  useEffect(() => {
    setDomain(null);
  }, [full.start, full.end]);
  const visible = domain ?? fitDomain(full.start, full.end);

  const plotRef = useRef<HTMLDivElement | null>(null);
  const [measuredWidth, setMeasuredWidth] = useState<number | null>(null);
  useEffect(() => {
    const el = plotRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect.width;
      if (next && next > 0) setMeasuredWidth(next);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const plotWidth = width ?? measuredWidth ?? FALLBACK_WIDTH_PX;

  const axisScale = createScaleMapping(visible.domainStart, visible.domainEnd, plotWidth);

  const { hover, pinned, getMarkerProps, closePinned } = useTimelineElementDetails({
    domainStart: visible.domainStart,
    domainEnd: visible.domainEnd,
  });

  // @implements WID-033 — a deploy entry is activatable: Enter/double-click
  // opens Before/After (SCR-017) for that deployment + environment, while a
  // single click keeps pinning the detail panel.
  const deployById = useMemo(() => new Map(deploys.map((d) => [d.id, d])), [deploys]);
  const capsuleProps = useCallback(
    (id: string) => {
      const details = detailsOf?.(id);
      const marker = details ? getMarkerProps(details) : undefined;
      const deploy = deployById.get(id);
      if (!deploy || !onOpenDeployment) return marker;
      const open = () => onOpenDeployment({ id: deploy.id, environment: deploy.environment });
      return {
        ...marker,
        role: "link",
        tabIndex: 0,
        "data-deploy-id": deploy.id,
        "data-environment": deploy.environment,
        onDoubleClick: open,
        onKeyDown: (e: React.KeyboardEvent<HTMLDivElement>) => {
          if (e.key === "Enter") open();
        },
      } as HTMLAttributes<HTMLDivElement>;
    },
    [detailsOf, getMarkerProps, deployById, onOpenDeployment],
  );

  const legendKeys = useMemo(
    () =>
      timelineLegendKeys({
        agentRuns: agentRuns.map((r) => ({ outcome: r.outcome })),
        clusterCount: clusterTimelineLabels(labels, axisScale).filter((n) => n.kind === "cluster")
          .length,
      }),
    [agentRuns, labels, axisScale],
  );

  const plotStyle: CSSProperties = { position: "relative", minWidth: 0 };

  return (
    <div className={`timeline-screen timeline-view${className ? ` ${className}` : ""}`} data-spec-id="SCR-010">
      {staleness && (
        <div className="timeline-stale-stand" role="alert">
          {uiText("timelineStandStale", { hours: staleness.lagHours })}
          {staleness.brokenSince !== undefined
            ? `; ${uiText("timelineDeployBroken", { since: formatWhen(new Date(staleness.brokenSince).toISOString()) })}`
            : ""}
        </div>
      )}
      <div className="timeline-toolbar">
        {placedCount > 0 && (
          <TimelineRangeChips
            domainStart={visible.domainStart}
            domainEnd={visible.domainEnd}
            fullStart={full.start}
            fullEnd={full.end}
            onViewportChange={setDomain}
            windowKey={windowKey}
            onWindowChange={onWindowChange}
          />
        )}
        <ViewLegend view="timeline" activeKeys={legendKeys} />
      </div>

      <div className="timeline-screen-body">
        <div className="timeline-screen-plot timeline-svg-wrap" ref={plotRef} style={plotStyle}>
          {placedCount === 0 ? (
            // Nothing has a resolvable time: the shared empty-state component
            // (WID-011) says so outright instead of an empty axis.
            <div className="timeline-screen-empty">
              {observationWindow ? (
                <NoObservationsState window={observationWindow} />
              ) : (
                <EmptyState message={uiText("timelineNothingPlaced")} />
              )}
            </div>
          ) : (
            <>
              <TimelineAxis scale={axisScale} />
              <TimelineLanes
                domainStart={visible.domainStart}
                domainEnd={visible.domainEnd}
                fullStart={full.start}
                fullEnd={full.end}
                width={plotWidth}
                height={lanesHeight}
                brushMode={brushMode}
                onViewportChange={setDomain}
                onBrushSelect={(range) => setDomain({ domainStart: range.start, domainEnd: range.end })}
              >
                {(scale) => (
                  <>
                    <TimelineDensityLayer
                      scale={scale}
                      labels={labels}
                      spans={spans}
                      idleThresholdMs={idleThresholdMs}
                      onExpandCluster={setDomain}
                    />
                    <TimelineCapsules
                      scale={scale}
                      deploys={deploys}
                      incidents={incidents}
                      agentRuns={agentRuns}
                      environmentOrder={environmentOrder}
                      sourceOrder={sourceOrder}
                      roleOrder={roleOrder}
                      roleLaneHeader={roleLaneHeader}
                      now={now}
                      capsuleProps={capsuleProps}
                    />
                  </>
                )}
              </TimelineLanes>
            </>
          )}
        </div>

        {/* @implements WID-041 — the details dock in the right panel, like the element card. */}
        {pinned && (
          <RightDetailPanel>
            <TimelineDetailsPanel details={pinned} onClose={closePinned} showFields={!pinnedExtra?.(pinned)}>
              {pinnedExtra?.(pinned)}
            </TimelineDetailsPanel>
          </RightDetailPanel>
        )}
      </div>

      {hover && <TimelineDetailsCard hover={hover} />}
    </div>
  );
}
