/**
 * @implements WID-039
 *
 * Collision sweep: runs the label-cluster detector (labelClustering.ts)
 * across a matrix of zoom levels and dense datasets — including a
 * 14-incident set modeled on the SRC-BUG-041 incident storm — and asserts
 * that no two rendered label/cluster bounding boxes ever intersect, at any
 * zoom level. Overlap *within* a screen box is exactly what clustering is
 * supposed to absorb into a single "×N" node; this is the property-style
 * backstop for that invariant across many (dataset, zoom) combinations, on
 * top of the example-based cases already in labelClustering.test.ts.
 */
import { describe, expect, it } from "vitest";
import { clusterTimelineLabels, type TimelineLabelInput, type TimelineLabelNode } from "../labelClustering";
import { createScaleMapping } from "../scaleMapping";

const CHAR_PX = 6.5; // matches capsuleLabel.ts's AVG_CHAR_PX_DEFAULT
const PADDING_PX = 12;

function estimateLabelWidth(text: string): number {
  return text.length * CHAR_PX + PADDING_PX;
}

/** Throws, naming the offending pair, if any two boxes in `nodes` overlap. */
function assertNoCollisions(nodes: readonly TimelineLabelNode[]): void {
  const boxes = nodes
    .map((node) => ({ start: node.x, end: node.x + node.width, node }))
    .sort((a, b) => a.start - b.start);
  for (let i = 1; i < boxes.length; i++) {
    const prev = boxes[i - 1];
    const curr = boxes[i];
    if (curr.start < prev.end - 1e-6) {
      throw new Error(
        `label boxes overlap: ${JSON.stringify(prev.node)} vs ${JSON.stringify(curr.node)}`,
      );
    }
  }
}

// 14 incidents modeled on the SRC-BUG-041 dataset: a storm of 7 incidents
// opened within five minutes of each other, plus scattered singles and a
// smaller second cluster later in the day.
function buildFourteenIncidents(): TimelineLabelInput[] {
  const MIN = 60_000;
  const stormStart = 10 * 60 * MIN; // 10:00 into the domain
  const offsets = [
    0,
    45_000,
    90_000,
    120_000,
    200_000,
    260_000,
    300_000, // storm: 7 incidents within 5 minutes
    3 * 60 * MIN,
    4 * 60 * MIN,
    6 * 60 * MIN,
    9 * 60 * MIN, // scattered afternoon singles
    12 * 60 * MIN,
    13 * 60 * MIN,
    13.5 * 60 * MIN, // a second, smaller cluster
  ];
  return offsets.map((offset, i) => {
    const id = `INC-${String(i + 1).padStart(3, "0")}`;
    return { id, time: stormStart + offset, labelWidth: estimateLabelWidth(id) };
  });
}

function buildDenseUniform(count: number, spacingMs: number, labelWidth: number): TimelineLabelInput[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `item-${i}`,
    time: i * spacingMs,
    labelWidth,
  }));
}

// Deterministic pseudo-random jitter (LCG) so the dataset is reproducible
// across runs and CI machines while still exercising uneven spacing.
function buildJittered(count: number, avgSpacingMs: number, labelWidth: number): TimelineLabelInput[] {
  let seed = 42;
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return seed / 0x7fffffff;
  };
  let t = 0;
  return Array.from({ length: count }, (_, i) => {
    t += avgSpacingMs * (0.2 + rand() * 1.6); // ranges from tightly packed to well spread
    return { id: `j-${i}`, time: t, labelWidth };
  });
}

const DATASETS: Record<string, () => TimelineLabelInput[]> = {
  "14 incidents (SRC-BUG-041 storm)": buildFourteenIncidents,
  "40 dense deploys, uniform spacing": () => buildDenseUniform(40, 5_000, 50),
  "25 jittered agent runs": () => buildJittered(25, 30_000, 60),
  "3 well-separated markers": () => buildDenseUniform(3, 60 * 60_000, 40),
};

// Zoom levels from fully collapsed to fully expanded: a fixed 24h domain
// rendered into increasingly wide pixel ranges.
const DOMAIN_MS = 24 * 60 * 60_000;
const ZOOM_LEVELS = [200, 800, 1500, 4000, 12_000, 50_000, 200_000];

describe("Timeline label collision detector sweep", () => {
  for (const [datasetName, build] of Object.entries(DATASETS)) {
    for (const rangeWidth of ZOOM_LEVELS) {
      it(`has no overlapping label boxes: ${datasetName} @ rangeWidth=${rangeWidth}px`, () => {
        const items = build();
        const scale = createScaleMapping(0, DOMAIN_MS, rangeWidth);

        const nodes = clusterTimelineLabels(items, scale);

        assertNoCollisions(nodes);

        // No item lost or duplicated by clustering, at any zoom level.
        const totalIds = nodes.reduce((sum, n) => sum + (n.kind === "cluster" ? n.ids.length : 1), 0);
        expect(totalIds).toBe(items.length);
      });
    }
  }

  it("fully declusters the 14-incident storm at a high enough zoom", () => {
    const items = buildFourteenIncidents();
    const scale = createScaleMapping(0, DOMAIN_MS, 200_000);

    const nodes = clusterTimelineLabels(items, scale);

    expect(nodes.every((n) => n.kind === "item")).toBe(true);
    expect(nodes).toHaveLength(14);
  });

  it("collapses the 14-incident storm's tight cluster when fully zoomed out", () => {
    const items = buildFourteenIncidents();
    const scale = createScaleMapping(0, DOMAIN_MS, 200);

    const nodes = clusterTimelineLabels(items, scale);

    expect(nodes.some((n) => n.kind === "cluster" && n.ids.length > 1)).toBe(true);
    assertNoCollisions(nodes);
  });
});
