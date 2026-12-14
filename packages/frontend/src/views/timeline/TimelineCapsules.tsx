"use client";

/**
 * @implements WID-037
 * @implements WID-038
 * @implements WID-140
 *
 * Renders the Timeline's three lane kinds: one lane per environment (deploy
 * MARKERS at the went-live moment resolved from the `deployment/recorded`
 * event by deploySpan.ts, captioned with version/short build hash; a marker
 * occupies its caption's width on the lane, so two markers whose captions
 * would collide are stacked on separate tracks), one lane per delivery source (incident segments from
 * open to close — an incident still open runs to `now`, clipped to the
 * window's right edge, and is drawn with an open right end so it reads as
 * unfinished; colored by phase), one lane per agent session (run capsules,
 * colored by outcome). It is the side that knows the three kinds: it names
 * each lane's kind and hands over its items, while the grouping/packing
 * (`layoutTimelineLanes`, laneLayout.ts) and the rows (`TimelineLaneRows`)
 * stay agnostic of what a capsule stands for. Colors come from
 * capsuleColors.ts; caption truncation for narrow capsules from
 * capsuleLabel.ts. Purely
 * presentational — `scale` and the three capsule lists are supplied by the
 * caller, matching TimelineAxis/TimelineLanes/TimelineDensityLayer.
 *
 * An agent run's `subagentCalls` render as branches anchored on the parent
 * run's "clock": each call's own start time is a point on the parent
 * capsule's timeline, and a thin vertical connector drops from that point to
 * a thin bar for the call, packed below the capsule via the same
 * `assignLaneTracks` interval-coloring used for the lanes themselves — calls
 * that overlap in time (parallel calls) land on separate stacked bars
 * instead of overlapping. The extra height those bars need is folded into
 * the lane's row layout (`computeLaneRowLayout`) so a run with subagent
 * branches pushes the track below it down rather than overlapping it.
 *
 * A branch stays inside the parent run's own time bounds: a call whose
 * recorded end runs past `run/end` (the parent's end event is written before
 * the child's, or the child never reported one) is clamped to the parent's
 * right edge and drawn with an open end, instead of trailing out under the
 * *next* run of the same role — where it would sit in that run's branch area
 * and overlap its bars. Clamping happens before the packing, so parallelism
 * is measured on the spans actually drawn.
 *
 * No item carries a browser `title`: the detail widget's hover card (WID-041,
 * attached through `capsuleProps`) is the only tooltip; the caption is kept
 * as `aria-label` for assistive tech.
 */
import { Fragment, type CSSProperties, type HTMLAttributes, type ReactNode } from "react";
import {
  assignLaneTracks,
  layoutTimelineLanes,
  type TimelineInterval,
  type TimelineLaneCapsuleInput,
  type TimelinePlacement,
} from "./laneLayout";
import { TimelineLaneRows } from "./TimelineLaneRows";
import { agentRunOutcomeColor, deployCapsuleColor, incidentPhaseColor } from "./capsuleColors";
import { truncateCapsuleLabel } from "./capsuleLabel";
import { deployCapsuleLabel, isDeployBuildUnconfirmed } from "./deploySpan";
import { incidentSegmentEnd, isIncidentOpen } from "./incidentSpan";
import type { ScaleMapping } from "./scaleMapping";
import { useModelFormatter } from "./modelFormatter";

export interface TimelineDeployCapsule {
  id: string;
  /** Lane key: the environment the deploy went to. */
  environment: string;
  /** Build start, ms epoch (`built_at`) — see deploySpan.ts. */
  start: number;
  /** Went-live time, ms epoch (`deployed_at`). Equal to `start` for a record
   * with no confirmed build, which still renders as a minimum-width capsule. */
  end: number;
  /** May be empty: the journal records plenty of deploys without one, and the
   * caption then falls back to the build hash (deploySpan.ts). */
  version: string;
  /** Full build hash; the caption shows it shortened. */
  buildHash?: string;
}

export interface TimelineIncidentCapsule {
  id: string;
  /** Lane key: the delivery source the incident was reported against. */
  source: string;
  /** Incident opened time, ms epoch. */
  start: number;
  /** Incident closed time, ms epoch. Absent while the incident is still open;
   * such a segment runs on to `now`/the window's right edge instead of
   * collapsing to a point — see incidentSpan.ts. */
  end?: number;
  /** The phase its source has in the delivery (`SourcePhase`) or the source
   * element's own status — one vocabulary, coloured by capsuleColors.ts. */
  phase: string;
  label: string;
}

export interface TimelineAgentSubagentCall {
  id: string;
  model?: string;
  /** Invocation start, ms epoch — the point on the parent run's "clock" the
   * branch connector drops from. */
  start: number;
  end: number;
  outcome?: string;
  reason?: string;
  label?: string;
}

export interface TimelineAgentRunCapsule {
  id: string;
  model?: string;
  /** The agent role that ran. */
  role: string;
  /** The agent session the run belongs to — the lane key; falls back to the
   * role when the run carries no session id. */
  session?: string;
  start: number;
  end: number;
  outcome: string;
  reason?: string;
  label: string;
  /** Subagent invocations and parallel calls made during this run, rendered
   * as branches/thin bars under the capsule rather than as their own lane. */
  subagentCalls?: readonly TimelineAgentSubagentCall[];
}

export interface TimelineCapsulesProps {
  scale: ScaleMapping;
  deploys?: readonly TimelineDeployCapsule[];
  incidents?: readonly TimelineIncidentCapsule[];
  agentRuns?: readonly TimelineAgentRunCapsule[];
  /** Fixed lane order within each group; lanes for unlisted keys are
   * appended alphabetically (see `layoutTimelineLanes`). */
  environmentOrder?: readonly string[];
  sourceOrder?: readonly string[];
  roleOrder?: readonly string[];
  /** Extra content of an agent-role lane's header, by lane key (WID-160). */
  roleLaneHeader?: (role: string) => ReactNode;
  trackHeightPx?: number;
  trackGapPx?: number;
  laneGapPx?: number;
  /** Minimum rendered capsule width, in px — keeps a zero/near-zero
   * duration capsule (e.g. an instantaneous deploy) visible as a capsule
   * rather than collapsing to nothing. */
  minCapsuleWidthPx?: number;
  /** Extra DOM props for the capsule of one item, by id. The way a caller
   * attaches behaviour this widget deliberately doesn't own — the screen
   * (`screens/timeline/TimelineScreen.tsx`) passes the detail widget's
   * hover/pin marker props through here, so a capsule opens the details
   * card/panel without this file knowing about either. The capsule's own
   * class/caption/geometry always win over what comes back. */
  capsuleProps?: (id: string) => HTMLAttributes<HTMLDivElement> | undefined;
  /** "Now", ms epoch — the right end of a still-open incident's segment
   * (clipped to the window). Injectable so a test pins it instead of racing
   * the wall clock. */
  now?: number;
  className?: string;
}

const TRACK_HEIGHT_PX_DEFAULT = 20;
const TRACK_GAP_PX_DEFAULT = 2;
const LANE_GAP_PX_DEFAULT = 6;
const MIN_CAPSULE_WIDTH_PX_DEFAULT = 4;
const SUBAGENT_BRANCH_GAP_PX_DEFAULT = 4;
const SUBAGENT_BAR_HEIGHT_PX_DEFAULT = 10;
const SUBAGENT_BAR_GAP_PX_DEFAULT = 2;
const CAPSULE_PADDING_PX = 3;
/** A deploy marker's caption width estimate (per character, plus the tick):
 * the marker reserves this much of its lane so captions never overlap. */
const DEPLOY_CAPTION_CHAR_PX = 6;
const DEPLOY_MARKER_TICK_PX = 10;

function deployMarkerWidthPx(label: string): number {
  return DEPLOY_MARKER_TICK_PX + label.length * DEPLOY_CAPTION_CHAR_PX;
}

/** The three lane kinds this widget declares to the (kind-agnostic) layout
 * engine; it is the caller of `layoutTimelineLanes`, not the engine, that
 * knows a lane groups an environment, a delivery source or an agent session. */
const LANE_KIND_ENVIRONMENT = "environment";
const LANE_KIND_DELIVERY_SOURCE = "delivery-source";
const LANE_KIND_AGENT_SESSION = "agent-session";

/** How one capsule looks; where it goes comes from the lane layout. */
interface RenderCapsule {
  color: string;
  label: string;
  outcome?: string;
  /** The item has no end of its own (an incident still open): the right edge
   * drawn is the window's, not the item's, so it is marked as an open end
   * rather than pretending to be a closed span. */
  openEnded?: boolean;
  /** A point event (a deploy): drawn as a tick at the left edge of its slot
   * with the caption beside it, not as a filled duration capsule. */
  marker?: boolean;
}

// @implements WID-037
function formatAbnormalRunOutcome(outcome: string, reason?: string): string | undefined {
  const normalized = outcome.toLowerCase();
  if (normalized === "aborted") {
    return reason && !outcome.includes(reason) ? `aborted (${reason})` : "aborted";
  }
  if (normalized === "lost") return "lost";
  return undefined;
}

/** A subagent call as it is drawn: its interval clamped into the parent run's
 * bounds, so the branch can only appear on the parent's own stretch of the
 * lane. */
interface SubagentSpan extends TimelineInterval {
  /** The call's recorded end is past the parent run's end, so the right edge
   * drawn is the parent's, not the call's — marked open rather than pretending
   * the call finished exactly when the run did. */
  openEnded: boolean;
}

/** Clamps a run's subagent calls into `[run.start, run.end]`. A call that lies
 * wholly outside stays visible as a zero-length span on the nearest edge of
 * the parent: dropping it would hide a recorded invocation, drawing it
 * unclamped would put it under a different run. */
function clampSubagentCalls(run: TimelineAgentRunCapsule): SubagentSpan[] {
  return (run.subagentCalls ?? []).map((call) => {
    const start = Math.min(Math.max(call.start, run.start), run.end);
    const end = Math.min(Math.max(call.end, start), run.end);
    return { id: call.id, start, end, openEnded: call.end > run.end };
  });
}

/** Packs one run's subagent spans into the minimum number of stacked tracks
 * (overlapping spans — parallel calls — never share one) via the same
 * interval-coloring `assignLaneTracks` uses for the lanes themselves. */
function layoutSubagentCalls(
  spans: readonly SubagentSpan[],
): { placements: TimelinePlacement<SubagentSpan>[]; trackCount: number } {
  const placements = assignLaneTracks(spans);
  const trackCount = placements.reduce((max, p) => Math.max(max, p.track + 1), 0);
  return { placements, trackCount };
}

/** Extra vertical space a run capsule needs below it for its subagent
 * branches/parallel-call bars — folded into the lane's row layout so the
 * track below is pushed down instead of being overlapped. */
function subagentExtraHeightPx(trackCount: number): number {
  if (trackCount === 0) return 0;
  return (
    SUBAGENT_BRANCH_GAP_PX_DEFAULT +
    trackCount * SUBAGENT_BAR_HEIGHT_PX_DEFAULT +
    (trackCount - 1) * SUBAGENT_BAR_GAP_PX_DEFAULT
  );
}

interface RenderGroupOptions {
  /** Lane kind this group declares to the layout engine. */
  laneKind: string;
  laneItems: readonly TimelineLaneCapsuleInput[];
  /** Lane keys to declare up front, in order; declared keys with nothing in
   * range still get an (empty) row. */
  laneKeyOrder: readonly string[] | undefined;
  byId: ReadonlyMap<string, RenderCapsule>;
  scale: ScaleMapping;
  trackHeightPx: number;
  trackGapPx: number;
  laneGapPx: number;
  minCapsuleWidthPx: number;
  /** Per-capsule extra height for the row layout; empty for groups that
   * never grow branches (deploys, incidents). */
  extraHeightById?: ReadonlyMap<string, number>;
  /** Renders the subagent branches/bars for one capsule, given the top (px)
   * its own track landed on. */
  renderExtras?: (id: string, top: number) => ReactNode;
  capsuleProps?: (id: string) => HTMLAttributes<HTMLDivElement> | undefined;
  laneHeader?: (laneKey: string) => ReactNode;
}

function renderGroup({
  laneKind,
  laneItems,
  laneKeyOrder,
  byId,
  scale,
  trackHeightPx,
  trackGapPx,
  laneGapPx,
  minCapsuleWidthPx,
  extraHeightById,
  renderExtras,
  capsuleProps,
  laneHeader,
}: RenderGroupOptions): ReactNode {
  const lanes = layoutTimelineLanes(laneItems, {
    lanes: (laneKeyOrder ?? []).map((laneKey) => ({ laneKind, laneKey })),
  });

  return (
    <TimelineLaneRows
      key={laneKind}
      scale={scale}
      lanes={lanes}
      trackHeightPx={trackHeightPx}
      trackGapPx={trackGapPx}
      laneGapPx={laneGapPx}
      minItemWidthPx={minCapsuleWidthPx}
      extraHeightPx={extraHeightById}
      renderLaneHeader={laneHeader && ((lane) => laneHeader(lane.laneKey))}
      renderCapsule={(placement, geometry) => {
        const capsule = byId.get(placement.id);
        if (!capsule) return null;
        if (capsule.marker) {
          return (
            <div
              {...capsuleProps?.(placement.id)}
              className="timeline-deploy-marker"
              data-testid="timeline-deploy-marker"
              aria-label={capsule.label}
              style={{
                position: "absolute",
                left: geometry.left,
                top: geometry.top,
                width: geometry.width,
                height: geometry.height,
                display: "flex",
                alignItems: "center",
                gap: 3,
                whiteSpace: "nowrap",
                fontSize: "0.7em",
                color: "var(--text)",
              }}
            >
              <span
                className="timeline-deploy-marker-tick"
                style={{ width: 3, alignSelf: "stretch", background: capsule.color, borderRadius: 1, flex: "none" }}
              />
              <span className="timeline-deploy-marker-label">{capsule.label}</span>
            </div>
          );
        }
        // @implements REQ-403 — fit the label to the content box (border-box
        // minus the 3 px side padding), so a narrow capsule never cuts its text.
        const label = truncateCapsuleLabel(capsule.label, geometry.width - 2 * CAPSULE_PADDING_PX);
        const style: CSSProperties = {
          position: "absolute",
          left: geometry.left,
          top: geometry.top,
          width: geometry.width,
          height: geometry.height,
          background: capsule.color,
          borderRadius: 3,
          overflow: "hidden",
          whiteSpace: "nowrap",
          fontSize: "0.7em",
          lineHeight: `${geometry.height}px`,
          padding: `0 ${CAPSULE_PADDING_PX}px`,
          color: "var(--bg)",
        };
        if (capsule.openEnded) {
          // No closing edge: the segment is cut off by the window, not by the
          // item, so its right end is drawn open (dashed, unrounded) — the
          // "incident:open-ended" legend notation.
          style.borderTopRightRadius = 0;
          style.borderBottomRightRadius = 0;
          style.borderRight = "2px dashed var(--bg)";
        }
        return (
          <Fragment>
            <div
              {...capsuleProps?.(placement.id)}
              className={`timeline-capsule${capsule.openEnded ? " timeline-capsule-open-ended" : ""}`}
              data-testid="timeline-capsule"
              data-outcome={capsule.outcome}
              data-open-ended={capsule.openEnded ? "true" : undefined}
              aria-label={capsule.label}
              style={style}
            >
              {label}
            </div>
            {renderExtras?.(placement.id, geometry.top)}
          </Fragment>
        );
      }}
    />
  );
}

export function TimelineCapsules({
  scale,
  deploys = [],
  incidents = [],
  agentRuns = [],
  environmentOrder,
  sourceOrder,
  roleOrder,
  roleLaneHeader,
  trackHeightPx = TRACK_HEIGHT_PX_DEFAULT,
  trackGapPx = TRACK_GAP_PX_DEFAULT,
  laneGapPx = LANE_GAP_PX_DEFAULT,
  minCapsuleWidthPx = MIN_CAPSULE_WIDTH_PX_DEFAULT,
  capsuleProps,
  now = Date.now(),
  className,
}: TimelineCapsulesProps) {
  const formatModel = useModelFormatter();
  const deployById = new Map<string, RenderCapsule>(
    deploys.map((d) => [
      d.id,
      {
        // A deploy the journal recorded without a build hash has no build
        // identity for its caption to show, so the capsule itself carries that
        // fact: the warning colour the legend explains as "deploy without a
        // confirmed build" (capsuleColors.ts) instead of looking like an
        // ordinary deploy with a suspiciously short caption.
        color: deployCapsuleColor(isDeployBuildUnconfirmed(d)),
        // Version plus the shortened build hash — the caption rule lives in
        // deploySpan.ts, so a caller handing over a full 40-char hash gets the
        // same short form as one that came through the resolver.
        label: deployCapsuleLabel(d),
        marker: true,
      },
    ]),
  );
  const msPerPx = scale.rangeWidth > 0 ? (scale.domainEnd - scale.domainStart) / scale.rangeWidth : 0;
  const incidentById = new Map<string, RenderCapsule>(
    incidents.map((i) => [
      i.id,
      { color: incidentPhaseColor(i.phase), label: i.label, openEnded: isIncidentOpen(i) },
    ]),
  );
  const runById = new Map<string, RenderCapsule>(
    agentRuns.map((r) => [r.id, {
      color: agentRunOutcomeColor(r.outcome),
      label: [r.label, formatModel(r.model), formatAbnormalRunOutcome(r.outcome, r.reason)].filter(Boolean).join(" · "),
      outcome: r.outcome.toLowerCase(),
    }]),
  );

  const subagentLayoutByRunId = new Map<
    string,
    { placements: TimelinePlacement<SubagentSpan>[]; trackCount: number }
  >();
  for (const run of agentRuns) {
    if (run.subagentCalls && run.subagentCalls.length > 0) {
      subagentLayoutByRunId.set(run.id, layoutSubagentCalls(clampSubagentCalls(run)));
    }
  }
  const runExtraHeightById = new Map<string, number>(
    [...subagentLayoutByRunId].map(([runId, layout]) => [runId, subagentExtraHeightPx(layout.trackCount)]),
  );
  const subagentCallsByRunId = new Map<string, ReadonlyMap<string, TimelineAgentSubagentCall>>(
    agentRuns
      .filter((r) => r.subagentCalls && r.subagentCalls.length > 0)
      .map((r) => [r.id, new Map(r.subagentCalls!.map((c) => [c.id, c]))]),
  );

  const renderSubagentExtras = (runId: string, parentTop: number): ReactNode => {
    const layout = subagentLayoutByRunId.get(runId);
    const callsById = subagentCallsByRunId.get(runId);
    if (!layout || !callsById) return null;
    const connectorTop = parentTop + trackHeightPx;
    const barsBaseTop = connectorTop + SUBAGENT_BRANCH_GAP_PX_DEFAULT;
    return (
      <Fragment>
        {layout.placements.map((placement) => {
          const call = callsById.get(placement.id);
          if (!call) return null;
          // Geometry from the clamped placement, not the call's own times: the
          // branch and its bar stay on the parent run's stretch of the lane.
          const left = scale.timeToPixel(placement.start);
          const width = Math.max(scale.timeToPixel(placement.end) - left, minCapsuleWidthPx);
          const barTop =
            barsBaseTop + placement.track * (SUBAGENT_BAR_HEIGHT_PX_DEFAULT + SUBAGENT_BAR_GAP_PX_DEFAULT);
          const color = call.outcome ? agentRunOutcomeColor(call.outcome) : "var(--text-muted)";
          const barStyle: CSSProperties = {
            position: "absolute",
            left,
            top: barTop,
            width,
            height: SUBAGENT_BAR_HEIGHT_PX_DEFAULT,
            background: color,
            borderRadius: 2,
          };
          if (placement.openEnded) {
            barStyle.borderTopRightRadius = 0;
            barStyle.borderBottomRightRadius = 0;
            barStyle.borderRight = "2px dashed var(--bg)";
          }
          return (
            <Fragment key={call.id}>
              <div
                className="timeline-subagent-branch"
                style={{
                  position: "absolute",
                  left,
                  top: connectorTop,
                  width: 1,
                  height: barTop - connectorTop,
                  background: color,
                }}
              />
              <div
                className="timeline-subagent-bar"
                data-parent-run-id={runId}
                data-open-ended={placement.openEnded ? "true" : undefined}
                aria-label={[call.label ?? call.id, formatModel(call.model), call.outcome ? formatAbnormalRunOutcome(call.outcome, call.reason) : undefined].filter(Boolean).join(" · ")}
                style={barStyle}
              />
            </Fragment>
          );
        })}
      </Fragment>
    );
  };

  const commonOptions = { scale, trackHeightPx, trackGapPx, laneGapPx, minCapsuleWidthPx, capsuleProps };

  const deployLanes = renderGroup({
    laneKind: LANE_KIND_ENVIRONMENT,
    // A deploy is a point (the went-live moment); its slot on the lane is the
    // caption's width, so markers whose captions would collide pack onto
    // separate tracks instead of printing over each other.
    laneItems: deploys.map((d) => ({
      id: d.id,
      laneKind: LANE_KIND_ENVIRONMENT,
      laneKey: d.environment,
      start: d.end,
      end: d.end + deployMarkerWidthPx(deployById.get(d.id)!.label) * msPerPx,
    })),
    laneKeyOrder: environmentOrder,
    byId: deployById,
    ...commonOptions,
  });
  const incidentLanes = renderGroup({
    laneKind: LANE_KIND_DELIVERY_SOURCE,
    // One lane per delivery source (`laneKey`), so incidents reported against
    // different sources never share a row. A still-open incident is laid out
    // with the end it is drawn with, so it also *packs* as a span running to
    // the window's edge and cannot be overlapped by a later incident of the
    // same source.
    laneItems: incidents.map((i) => ({
      id: i.id,
      laneKind: LANE_KIND_DELIVERY_SOURCE,
      laneKey: i.source,
      start: i.start,
      end: incidentSegmentEnd(i, now, scale.domainEnd),
    })),
    laneKeyOrder: sourceOrder,
    byId: incidentById,
    ...commonOptions,
  });
  const runLanes = renderGroup({
    laneKind: LANE_KIND_AGENT_SESSION,
    laneItems: agentRuns.map((r) => ({
      id: r.id,
      laneKind: LANE_KIND_AGENT_SESSION,
      laneKey: r.session ?? r.role,
      start: r.start,
      end: r.end,
    })),
    laneKeyOrder: roleOrder,
    byId: runById,
    extraHeightById: runExtraHeightById,
    renderExtras: renderSubagentExtras,
    laneHeader: roleLaneHeader,
    ...commonOptions,
  });

  return (
    <div
      className={`timeline-capsules${className ? ` ${className}` : ""}`}
      data-spec-id="WID-038"
      style={{ display: "flex", flexDirection: "column", gap: laneGapPx, width: scale.rangeWidth }}
    >
      {deployLanes}
      {incidentLanes}
      {runLanes}
    </div>
  );
}
