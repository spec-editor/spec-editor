// @vitest-environment jsdom
/**
 * @implements WID-040
 *
 * Interaction tests for the 24h/7d/30d/All preset chips: clicking a chip
 * sets the viewport (via the same `onViewportChange` zoom/pan/brush use),
 * and only the chip matching the live domain renders as active. The pure
 * preset math is covered by `rangePresets.test.ts`.
 */
import type { ComponentProps } from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TimelineRangeChips } from "../TimelineRangeChips";
import { RANGE_PRESETS, domainForPreset } from "../rangePresets";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const DAY_MS = 24 * 60 * 60 * 1000;
const FULL_START = 0;
const FULL_END = 100 * DAY_MS;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
});

function renderChips(props: Partial<ComponentProps<typeof TimelineRangeChips>> = {}) {
  const onViewportChange = vi.fn();
  act(() => {
    root.render(
      <TimelineRangeChips
        domainStart={FULL_END - DAY_MS}
        domainEnd={FULL_END}
        fullStart={FULL_START}
        fullEnd={FULL_END}
        onViewportChange={onViewportChange}
        {...props}
      />,
    );
  });
  const chip = (key: string) =>
    Array.from(container.querySelectorAll<HTMLButtonElement>("button.timeline-range-chip")).find(
      (b) => b.textContent === RANGE_PRESETS.find((p) => p.key === key)!.label,
    )!;
  return { onViewportChange, chip };
}

describe("TimelineRangeChips — clicking a preset", () => {
  it("sets the viewport to the clicked preset's domain", () => {
    const { onViewportChange, chip } = renderChips();
    act(() => {
      chip("7d").click();
    });
    const preset7d = RANGE_PRESETS.find((p) => p.key === "7d")!;
    expect(onViewportChange).toHaveBeenCalledWith(domainForPreset(preset7d, FULL_START, FULL_END));
  });

  it("the All chip fits the entire [fullStart, fullEnd] range", () => {
    const { onViewportChange, chip } = renderChips();
    act(() => {
      chip("all").click();
    });
    const presetAll = RANGE_PRESETS.find((p) => p.key === "all")!;
    expect(onViewportChange).toHaveBeenCalledWith(domainForPreset(presetAll, FULL_START, FULL_END));
  });
});

describe("TimelineRangeChips — active state", () => {
  it("marks only the chip matching the current viewport as active", () => {
    const preset7d = RANGE_PRESETS.find((p) => p.key === "7d")!;
    const domain = domainForPreset(preset7d, FULL_START, FULL_END);
    const { chip } = renderChips({ domainStart: domain.domainStart, domainEnd: domain.domainEnd });

    for (const preset of RANGE_PRESETS) {
      expect(chip(preset.key).getAttribute("aria-pressed")).toBe(String(preset.key === "7d"));
    }
  });

  it("no chip is active once the viewport has moved away from every preset (zoom/pan/brush)", () => {
    const { chip } = renderChips({ domainStart: 12_345, domainEnd: 54_321 });
    for (const preset of RANGE_PRESETS) {
      expect(chip(preset.key).getAttribute("aria-pressed")).toBe("false");
    }
  });
});
