"use client";

/**
 * @implements WID-040
 *
 * Toolbar of fixed 24h/7d/30d/All quick-range chips for the Timeline.
 * Presets among several ways to set the viewport, not the only one: a click
 * calls the same `onViewportChange` the zoom/pan/brush gestures in
 * TimelineLanes use (see rangePresets.ts), and a chip only renders "active"
 * while the live `domainStart`/`domainEnd` still match that preset — any
 * zoom, pan or brush moves the domain away and every chip reverts to
 * inactive on the next render, with no separate "selected chip" state here
 * that would need clearing.
 */
import type { Domain } from "./viewportInteractions";
import { RANGE_PRESETS, domainForPreset, matchesPreset } from "./rangePresets";

export interface TimelineRangeChipsProps {
  domainStart: number;
  domainEnd: number;
  fullStart: number;
  fullEnd: number;
  onViewportChange: (domain: Domain) => void;
  className?: string;
  /** Selected observation window (`?window=`); when set with `onWindowChange`,
   * a chip sets the queried window instead of just the viewport. */
  windowKey?: string;
  onWindowChange?: (window: string) => void;
}

export function TimelineRangeChips({
  domainStart,
  domainEnd,
  fullStart,
  fullEnd,
  onViewportChange,
  className,
  windowKey,
  onWindowChange,
}: TimelineRangeChipsProps) {
  const domain: Domain = { domainStart, domainEnd };

  return (
    <div
      className={`timeline-range-chips${className ? ` ${className}` : ""}`}
      data-spec-id="WID-040"
      style={{ display: "inline-flex", gap: 4, alignItems: "center" }}
    >
      {RANGE_PRESETS.map((preset) => {
        const active = onWindowChange
          ? windowKey === preset.key
          : matchesPreset(domain, preset, fullStart, fullEnd);
        return (
          <button
            key={preset.key}
            type="button"
            className={`timeline-range-chip${active ? " timeline-range-chip-active" : ""}`}
            aria-pressed={active}
            style={{ padding: "2px 8px" }}
            onClick={() =>
              onWindowChange
                ? onWindowChange(preset.key)
                : onViewportChange(domainForPreset(preset, fullStart, fullEnd))
            }
          >
            {preset.label}
          </button>
        );
      })}
    </div>
  );
}
