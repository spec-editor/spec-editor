// @vitest-environment jsdom
/**
 * @implements WID-038
 *
 * Component-level test of the lane skeleton on synthetic intervals only: no
 * deploys, incidents or agent runs appear here, which is the point — the
 * rows engine takes the lane kind and the lane's items from outside, so a
 * made-up kind with made-up intervals must lay out exactly like the real
 * ones. Covers N overlapping intervals landing on N non-overlapping
 * sub-rows, row height following the lane's maximum parallelism up and down,
 * and a declared-but-empty lane still drawing its row.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { TimelineLaneRows } from "../TimelineLaneRows";
import { layoutTimelineLanes, type TimelineLaneCapsuleInput } from "../laneLayout";
import { createScaleMapping } from "../scaleMapping";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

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

const scale = createScaleMapping(0, 1000, 1000);
const TRACK_HEIGHT_PX = 20;
const TRACK_GAP_PX = 2;

/** Renders synthetic intervals of a caller-invented kind through the engine. */
function renderIntervals(
  items: readonly TimelineLaneCapsuleInput[],
  declared?: readonly { laneKind: string; laneKey: string }[],
) {
  act(() => {
    root.render(
      <TimelineLaneRows
        scale={scale}
        lanes={layoutTimelineLanes(items, declared ? { lanes: declared } : {})}
        trackHeightPx={TRACK_HEIGHT_PX}
        trackGapPx={TRACK_GAP_PX}
        renderCapsule={(placement, geometry) => (
          <div
            className="test-item"
            data-item-id={placement.id}
            style={{
              position: "absolute",
              left: geometry.left,
              top: geometry.top,
              width: geometry.width,
              height: geometry.height,
            }}
          />
        )}
      />,
    );
  });
}

function rowFor(laneKey: string): HTMLElement {
  return container.querySelector(`.timeline-lane-row[data-lane-key="${laneKey}"]`) as HTMLElement;
}

function items(count: number): TimelineLaneCapsuleInput[] {
  // `count` intervals all overlapping the instant 500 → maximum parallelism
  // equals `count`.
  return Array.from({ length: count }, (_, i) => ({
    id: `x${i}`,
    laneKind: "synthetic",
    laneKey: "lane-1",
    start: i * 10,
    end: 1000 - i * 10,
  }));
}

describe("TimelineLaneRows", () => {
  it("draws N time-overlapping intervals in N sub-rows that never overlap", () => {
    renderIntervals(items(4));

    const rendered = Array.from(container.querySelectorAll(".test-item")) as HTMLElement[];
    expect(rendered).toHaveLength(4);

    const tops = rendered.map((el) => parseFloat(el.style.top));
    expect(new Set(tops).size).toBe(4);
    // Every pair is separated vertically by at least a full track height, so
    // no two boxes can touch however wide they are.
    const sorted = [...tops].sort((a, b) => a - b);
    for (let i = 1; i < sorted.length; i++) {
      expect(sorted[i] - sorted[i - 1]).toBeGreaterThanOrEqual(TRACK_HEIGHT_PX);
    }
  });

  it("grows the row height with the lane's maximum parallelism", () => {
    renderIntervals(items(1));
    const oneDeep = parseFloat(rowFor("lane-1").style.height);
    renderIntervals(items(3));
    const threeDeep = parseFloat(rowFor("lane-1").style.height);

    expect(oneDeep).toBe(TRACK_HEIGHT_PX);
    expect(threeDeep).toBe(3 * TRACK_HEIGHT_PX + 2 * TRACK_GAP_PX);
    expect(threeDeep).toBeGreaterThan(oneDeep);
  });

  it("shrinks the row height again when parallelism falls", () => {
    renderIntervals(items(3));
    const threeDeep = parseFloat(rowFor("lane-1").style.height);
    renderIntervals(items(1));
    const oneDeep = parseFloat(rowFor("lane-1").style.height);

    expect(oneDeep).toBeLessThan(threeDeep);
  });

  it("renders a declared lane with no items as an empty row, one track tall", () => {
    renderIntervals(items(1), [
      { laneKind: "synthetic", laneKey: "lane-1" },
      { laneKind: "synthetic", laneKey: "lane-empty" },
    ]);

    const empty = rowFor("lane-empty");
    expect(empty).not.toBeNull();
    expect(empty.getAttribute("data-lane-empty")).toBe("true");
    expect(parseFloat(empty.style.height)).toBe(TRACK_HEIGHT_PX);
    expect(empty.querySelectorAll(".test-item")).toHaveLength(0);
    // Declared order is the render order, so the empty lane holds its place.
    const rows = Array.from(container.querySelectorAll(".timeline-lane-row")) as HTMLElement[];
    expect(rows.map((r) => r.getAttribute("data-lane-key"))).toEqual(["lane-1", "lane-empty"]);
  });

  it("tags each row with the lane kind and key the caller supplied", () => {
    renderIntervals(items(1));

    const row = rowFor("lane-1");
    expect(row.getAttribute("data-lane-kind")).toBe("synthetic");
    expect(row.getAttribute("data-lane-empty")).toBeNull();
  });

  it("reserves a capsule's slot even when the caller renders nothing for it", () => {
    act(() => {
      root.render(
        <TimelineLaneRows
          scale={scale}
          lanes={layoutTimelineLanes(items(2))}
          trackHeightPx={TRACK_HEIGHT_PX}
          trackGapPx={TRACK_GAP_PX}
        />,
      );
    });

    const row = rowFor("lane-1");
    expect(parseFloat(row.style.height)).toBe(2 * TRACK_HEIGHT_PX + TRACK_GAP_PX);
    // The row holds its lane name and nothing else: no capsule was rendered,
    // yet the slots still shaped the row.
    expect(row.querySelectorAll(".test-item")).toHaveLength(0);
  });
});
