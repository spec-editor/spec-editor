"use client";

/**
 * @implements WID-040
 *
 * The Timeline's interactive lanes area: hosts whatever the lanes/rows
 * render (`children`, laid out by the caller through the same `scale` this
 * component exposes) and wires wheel-zoom, drag-to-pan, double-click-to-fit
 * and brush-select on top of it via `useTimelineLanesInteraction`. See that
 * hook for the pan/brush/touch-scroll rationale; this component is
 * presentation only — the brush overlay and cursor affordance.
 */
import type { CSSProperties, ReactNode } from "react";
import { useTimelineLanesInteraction } from "./useTimelineLanesInteraction";
import type { Domain, TimeRange } from "./viewportInteractions";
import type { ScaleMapping } from "./scaleMapping";

export interface TimelineLanesProps {
  domainStart: number;
  domainEnd: number;
  fullStart: number;
  fullEnd: number;
  width: number;
  height?: number;
  onViewportChange: (domain: Domain) => void;
  onBrushSelect?: (range: TimeRange) => void;
  minSpanMs?: number;
  brushMode?: boolean;
  className?: string;
  /** Rendered inside the interactive surface; receives the live `scale` so
   * lane content stays in sync with the in-progress zoom/pan. */
  children?: ReactNode | ((scale: ScaleMapping) => ReactNode);
}

export function TimelineLanes({
  domainStart,
  domainEnd,
  fullStart,
  fullEnd,
  width,
  height = 120,
  onViewportChange,
  onBrushSelect,
  minSpanMs,
  brushMode,
  className,
  children,
}: TimelineLanesProps) {
  const { containerRef, scale, brushPx, isPanning, onPointerDown, onDoubleClick } = useTimelineLanesInteraction({
    domainStart,
    domainEnd,
    fullStart,
    fullEnd,
    width,
    onViewportChange,
    onBrushSelect,
    minSpanMs,
    brushMode,
  });

  const style: CSSProperties = {
    position: "relative",
    width,
    height,
    overflow: "hidden",
    // Pointer events fully own gestures that start inside this widget; a
    // touch drag here pans/brushes rather than scrolling the page, the same
    // trade-off a map or video scrubber makes. Nothing outside the
    // container is affected — see useTimelineLanesInteraction.ts.
    touchAction: "none",
    cursor: brushMode ? "crosshair" : isPanning ? "grabbing" : "grab",
  };

  return (
    <div
      ref={containerRef}
      className={`timeline-lanes${className ? ` ${className}` : ""}`}
      data-spec-id="WID-040"
      style={style}
      onPointerDown={onPointerDown}
      onDoubleClick={onDoubleClick}
    >
      {typeof children === "function" ? children(scale) : children}
      {brushPx && (
        <div
          className="timeline-lanes-brush"
          style={{
            position: "absolute",
            top: 0,
            bottom: 0,
            left: brushPx.start,
            width: Math.max(brushPx.end - brushPx.start, 1),
            background: "var(--timeline-brush-fill, rgba(66, 133, 244, 0.25))",
            border: "1px solid var(--timeline-brush-border, var(--accent))",
            pointerEvents: "none",
          }}
        />
      )}
    </div>
  );
}
