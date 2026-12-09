/**
 * @implements WID-040
 *
 * Renders the Timeline's time axis, wiring the adaptive tick generator
 * (axisTicks.ts) to screen pixels via the shared `ScaleMapping`. Major ticks
 * get a label; minor ticks are plain marks. Purely presentational — zoom/pan
 * state lives with the caller, which recomputes `scale` and passes it down.
 *
 * @implements REQ-403 — tick labels sit in the axis's own bottom row, below the
 * zone label, so they never spill over the density layer or the lanes.
 */

import type { ScaleMapping } from "./scaleMapping";
import { zoneLabel } from "./timeZone";
import { generateAxisTicks, type GenerateAxisTicksOptions } from "./axisTicks";

export interface TimelineAxisProps {
  scale: ScaleMapping;
  height?: number;
  options?: GenerateAxisTicksOptions;
  className?: string;
  /** Display in UTC instead of the browser's local zone. */
  utc?: boolean;
}

export function TimelineAxis({ scale, height = 44, options, className, utc = false }: TimelineAxisProps) {
  const ticks = generateAxisTicks(scale, { ...options, utc });

  return (
    <div
      className={`timeline-axis${className ? ` ${className}` : ""}`}
      data-spec-id="WID-040"
      style={{ position: "relative", width: scale.rangeWidth, height }}
    >
      {ticks.map((tick) => (
        <div
          key={`${tick.kind}-${tick.time}`}
          className={`timeline-axis-tick timeline-axis-tick-${tick.kind}`}
          style={{
            position: "absolute",
            left: tick.x,
            top: 0,
            bottom: 0,
            borderLeft: tick.kind === "major" ? "1px solid var(--border-strong, var(--text-muted))" : "1px solid var(--border-weak, var(--border))",
          }}
        >
          {tick.kind === "major" && (
            <span
              className="timeline-axis-label"
              data-time={tick.time}
              style={{ position: "absolute", bottom: 0, left: 2, whiteSpace: "nowrap" }}
            >
              {tick.label}
            </span>
          )}
        </div>
      ))}
      <span
        className="timeline-axis-zone"
        data-spec-id="WID-111"
        style={{ position: "absolute", top: 0, right: 2, whiteSpace: "nowrap" }}
      >
        {zoneLabel(scale.domainEnd, utc)}
      </span>
    </div>
  );
}
