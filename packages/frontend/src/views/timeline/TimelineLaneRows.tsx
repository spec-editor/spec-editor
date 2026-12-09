"use client";

/**
 * @implements WID-038
 *
 * The lane skeleton: turns lanes laid out by laneLayout.ts into rows on
 * screen. Deliberately blind to what an item is — it receives lanes whose
 * kind and items the caller supplied, positions each item on the track the
 * packing gave it (so time-overlapping items can't collide) and sizes every
 * row from its own track layout, i.e. from that lane's maximum parallelism.
 * What a row's items *look like* is the caller's `renderCapsule`; what goes
 * in a lane and under which kind is the caller's grouping. TimelineCapsules
 * builds the environment/delivery-source/agent-role capsules on top of this.
 *
 * A declared lane holding nothing still gets a row, one track tall: an
 * environment with no deploys in view, or an idle agent role, keeps its place
 * against the axis instead of letting the lanes below it jump up between
 * renders.
 *
 * Every row shows its lane key as its name (and carries it as the row's
 * accessible name): "one lane per delivery source" is only readable if the
 * source each row stands for is on screen, so `checkout-api` and
 * `payments-api` are told apart by eye and not just by a data attribute.
 */
import { Fragment, type CSSProperties, type ReactNode } from "react";
import {
  computeLaneRowLayout,
  type TimelineLane,
  type TimelineLaneCapsulePlacement,
} from "./laneLayout";
import type { ScaleMapping } from "./scaleMapping";

/** Where the engine put one item, in pixels — everything a caller needs to
 * draw it without redoing the time→pixel or track→top arithmetic. */
export interface TimelineCapsuleGeometry {
  left: number;
  width: number;
  /** Top of the item's own track within its row. */
  top: number;
  height: number;
}

export interface TimelineLaneRowsProps {
  scale: ScaleMapping;
  /** Lanes from `layoutTimelineLanes`, rendered in the order given. */
  lanes: readonly TimelineLane[];
  trackHeightPx?: number;
  trackGapPx?: number;
  laneGapPx?: number;
  /** Minimum rendered item width, in px — keeps a zero/near-zero duration
   * item visible instead of collapsing it to nothing. */
  minItemWidthPx?: number;
  /** Extra height, by item id, that an item needs below its own row (e.g.
   * branches drawn under it); widens its whole track so the next track is
   * pushed down rather than overlapped. See `computeLaneRowLayout`. */
  extraHeightPx?: ReadonlyMap<string, number>;
  /** Draws one item. Returning `null` leaves the slot empty but still
   * reserved, so the lane's geometry doesn't depend on the renderer. */
  renderCapsule?: (
    placement: TimelineLaneCapsulePlacement,
    geometry: TimelineCapsuleGeometry,
  ) => ReactNode;
  /** Extra content of a lane's header, next to the lane name (e.g. the role's KPIs). */
  renderLaneHeader?: (lane: TimelineLane) => ReactNode;
  className?: string;
}

const TRACK_HEIGHT_PX_DEFAULT = 20;
const TRACK_GAP_PX_DEFAULT = 2;
const LANE_GAP_PX_DEFAULT = 6;
const MIN_ITEM_WIDTH_PX_DEFAULT = 4;

export function TimelineLaneRows({
  scale,
  lanes,
  trackHeightPx = TRACK_HEIGHT_PX_DEFAULT,
  trackGapPx = TRACK_GAP_PX_DEFAULT,
  laneGapPx = LANE_GAP_PX_DEFAULT,
  minItemWidthPx = MIN_ITEM_WIDTH_PX_DEFAULT,
  extraHeightPx,
  renderCapsule,
  renderLaneHeader,
  className,
}: TimelineLaneRowsProps) {
  const containerStyle: CSSProperties = {
    display: "flex",
    flexDirection: "column",
    gap: laneGapPx,
    width: scale.rangeWidth,
  };

  return (
    <div
      className={`timeline-lane-rows${className ? ` ${className}` : ""}`}
      data-spec-id="WID-038"
      style={containerStyle}
    >
      {lanes.map((lane) => {
        const rowLayout = computeLaneRowLayout(lane, trackHeightPx, trackGapPx, extraHeightPx);
        const isEmpty = lane.trackCount === 0;
        return (
          <div
            key={`${lane.laneKind}-${lane.laneKey}`}
            className="timeline-lane-row"
            data-lane-kind={lane.laneKind}
            data-lane-key={lane.laneKey}
            data-lane-empty={isEmpty ? "true" : undefined}
            aria-label={lane.laneKey}
            style={{
              position: "relative",
              width: scale.rangeWidth,
              height: isEmpty ? trackHeightPx : rowLayout.height,
            }}
          >
            {lane.capsules.map((placement) => {
              const left = scale.timeToPixel(placement.start);
              const width = Math.max(scale.timeToPixel(placement.end) - left, minItemWidthPx);
              const geometry: TimelineCapsuleGeometry = {
                left,
                width,
                top: rowLayout.trackTop[placement.track],
                height: trackHeightPx,
              };
              return <Fragment key={placement.id}>{renderCapsule?.(placement, geometry)}</Fragment>;
            })}
            {/* Drawn last (over the capsules) so the row stays identifiable
             * even when a capsule starts at the very left edge; never takes
             * pointer events, so it can't shadow a capsule's hover/pin. */}
            <div
              className="timeline-lane-header"
              style={{
                position: "absolute",
                left: 0,
                top: 0,
                maxWidth: renderLaneHeader ? "75%" : "40%",
                display: "flex",
                alignItems: "center",
                pointerEvents: "none",
              }}
            >
              <span
                className="timeline-lane-name"
                style={{
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  fontSize: "0.65em",
                  lineHeight: `${trackHeightPx}px`,
                  padding: "0 3px",
                  color: "var(--text-muted)",
                  background: "var(--bg)",
                  opacity: 1,
                }}
              >
                {lane.laneKey}
              </span>
              {renderLaneHeader?.(lane)}
            </div>
          </div>
        );
      })}
    </div>
  );
}
