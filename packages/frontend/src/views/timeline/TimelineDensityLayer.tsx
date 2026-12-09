"use client";

/**
 * @implements WID-039
 *
 * Renders the Timeline's density controls on top of a lanes/markers area:
 * overlapping labels collapse into "×N" cluster markers (labelClustering.ts)
 * and idle stretches longer than the widget's configurable threshold
 * collapse into a "seam" annotated with how much time it skipped
 * (idleGaps.ts). Purely presentational — `scale` and the raw `labels`/
 * `spans` come from the caller, which owns zoom/pan state, matching
 * TimelineAxis/TimelineLanes.
 *
 * Clicking a cluster marker zooms into its member span (`onExpandCluster`,
 * typically the same `onViewportChange` handler `TimelineLanes` uses for
 * wheel-zoom) — a second, click-driven way to reach the same declustered
 * view that zooming in already produces.
 */
import {
  clusterExpandDomain,
  clusterTimelineLabels,
  type ClusterTimelineLabelsOptions,
  type TimelineLabelInput,
} from "./labelClustering";
import { detectIdleGaps, visibleSeamLabelIndices, type DetectIdleGapsOptions, type TimelineIdleSpanInput } from "./idleGaps";
import type { ScaleMapping } from "./scaleMapping";
import type { Domain } from "./viewportInteractions";
import { uiText } from "@/config/uiPresentation";

export interface TimelineDensityLayerProps {
  scale: ScaleMapping;
  /** Markers/labels to cluster when they overlap on screen. */
  labels: readonly TimelineLabelInput[];
  /** Occupied intervals (deploys, incidents, agent runs) used to find idle
   * stretches between them. */
  spans: readonly TimelineIdleSpanInput[];
  /** Idle-gap threshold, in ms, sourced from the widget's configuration.
   * Default 30 minutes (`IDLE_GAP_THRESHOLD_MS_DEFAULT`). */
  idleThresholdMs?: DetectIdleGapsOptions["thresholdMs"];
  /** Minimum pixel gap between two label boxes before they cluster. */
  clusterGapPx?: ClusterTimelineLabelsOptions["gapPx"];
  /** Called with the domain to zoom into when a cluster marker is clicked. */
  onExpandCluster?: (domain: Domain) => void;
  height?: number;
  className?: string;
}

export function TimelineDensityLayer({
  scale,
  labels,
  spans,
  idleThresholdMs,
  clusterGapPx,
  onExpandCluster,
  height = 24,
  className,
}: TimelineDensityLayerProps) {
  const labelNodes = clusterTimelineLabels(labels, scale, { gapPx: clusterGapPx });
  const gapNodes = detectIdleGaps(spans, scale, { thresholdMs: idleThresholdMs });
  const shownSeamLabels = visibleSeamLabelIndices(gapNodes);

  return (
    <div
      className={`timeline-density-layer${className ? ` ${className}` : ""}`}
      data-spec-id="WID-039"
      style={{ position: "relative", width: scale.rangeWidth, height, pointerEvents: "none" }}
    >
      {gapNodes.map((gap, i) => (
        <div
          key={`gap-${gap.start}-${gap.end}`}
          className="timeline-idle-seam"
          title={gap.label}
          style={{
            position: "absolute",
            left: gap.x,
            width: Math.max(gap.width, 1),
            top: 0,
            bottom: 0,
            background: "var(--timeline-idle-seam-fill, repeating-linear-gradient(45deg, rgba(120,120,120,0.15), rgba(120,120,120,0.15) 4px, transparent 4px, transparent 8px))",
            borderLeft: "1px dashed var(--timeline-idle-seam-border, var(--text-muted))",
            borderRight: "1px dashed var(--timeline-idle-seam-border, var(--text-muted))",
          }}
        >
          {shownSeamLabels.has(i) && <span
            className="timeline-idle-seam-label"
            style={{
              position: "absolute",
              top: "50%",
              left: "50%",
              transform: "translate(-50%, -50%)",
              whiteSpace: "nowrap",
              fontSize: "0.75em",
              color: "var(--timeline-idle-seam-text, var(--text-dim))",
            }}
          >
            {gap.label}
          </span>}
        </div>
      ))}
      {labelNodes.map((node) =>
        node.kind === "cluster" ? (
          <button
            key={`cluster-${node.ids.join(",")}`}
            type="button"
            className="timeline-label-cluster"
            title={uiText("timelineClusterTip", { label: node.label, count: node.ids.length })}
            onClick={() => onExpandCluster?.(clusterExpandDomain(node))}
            style={{
              position: "absolute",
              left: node.x,
              width: Math.max(node.width, 1),
              top: 0,
              bottom: 0,
              pointerEvents: "auto",
              cursor: onExpandCluster ? "zoom-in" : "default",
              border: "1px solid var(--timeline-cluster-border, var(--accent))",
              borderRadius: 4,
              background: "var(--timeline-cluster-fill, rgba(66, 133, 244, 0.15))",
              font: "inherit",
              fontSize: "0.75em",
              lineHeight: `${height}px`,
              textAlign: "center",
              padding: 0,
            }}
          >
            {node.label}
          </button>
        ) : (
          <div
            key={`item-${node.id}`}
            className="timeline-label-item"
            style={{
              position: "absolute",
              left: node.x,
              width: node.width,
              top: 0,
              bottom: 0,
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
              fontSize: "0.75em",
              lineHeight: `${height}px`,
            }}
          >
            {node.id}
          </div>
        ),
      )}
    </div>
  );
}
