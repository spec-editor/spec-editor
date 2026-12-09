"use client";

/**
 * @implements WID-041
 *
 * Cursor-anchored hover card for Timeline elements — the replacement for a
 * native `title`/SVG `<title>` tooltip, which can only show one plain
 * string. Renders `who`/`what`/`duration`/`outcome`/`cost` as separate
 * fields, skipping whatever doesn't apply to the hovered element (see
 * `renderDetailFields`). Positioning (cursor-anchored, edge-clamped) is
 * `hoverCardPositioning.ts`; show/hide timing and hide-on-pan/zoom live in
 * `useTimelineElementDetails.ts`. `pointerEvents: none` so the card itself
 * never steals the hover it's describing.
 */
import { useLayoutEffect, useRef, useState } from "react";
import { computeHoverCardPosition, type HoverCardPosition } from "./hoverCardPositioning";
import type { TimelineHoverState } from "./useTimelineElementDetails";
import { useModelFormatter } from "./modelFormatter";
import { renderDetailFields } from "./timelineDetails";

export interface TimelineDetailsCardProps {
  hover: TimelineHoverState;
}

export function TimelineDetailsCard({ hover }: TimelineDetailsCardProps) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<HoverCardPosition>({ top: hover.y, left: hover.x });

  useLayoutEffect(() => {
    const el = ref.current;
    const size = el ? { width: el.offsetWidth, height: el.offsetHeight } : { width: 0, height: 0 };
    setPos(
      computeHoverCardPosition(
        { x: hover.x, y: hover.y },
        size,
        { width: window.innerWidth, height: window.innerHeight },
      ),
    );
  }, [hover.x, hover.y, hover.details.id]);

  const formatModel = useModelFormatter();
  const fields = renderDetailFields(hover.details, formatModel);

  return (
    <div
      ref={ref}
      className="timeline-details-card"
      data-spec-id="WID-041"
      role="tooltip"
      style={{
        position: "fixed",
        top: pos.top,
        left: pos.left,
        pointerEvents: "none",
        zIndex: 1000,
      }}
    >
      <div className="timeline-details-card-title">{hover.details.what}</div>
      {fields.map((field) => (
        <div key={field.label} className="timeline-details-card-row">
          <span className="timeline-details-card-label">{field.label}</span>
          <span className="timeline-details-card-value">{field.value}</span>
        </div>
      ))}
    </div>
  );
}
