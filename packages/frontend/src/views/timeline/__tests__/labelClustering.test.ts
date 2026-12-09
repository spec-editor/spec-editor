import { describe, expect, it } from "vitest";
import { clusterExpandDomain, clusterTimelineLabels, type TimelineLabelInput } from "../labelClustering";
import { createScaleMapping } from "../scaleMapping";
import { MIN_SPAN_MS_DEFAULT } from "../viewportInteractions";

describe("clusterTimelineLabels", () => {
  it("keeps well-separated labels as individual items", () => {
    const scale = createScaleMapping(0, 100_000, 1000);
    const items: TimelineLabelInput[] = [
      { id: "a", time: 0, labelWidth: 40 },
      { id: "b", time: 50_000, labelWidth: 40 },
      { id: "c", time: 100_000, labelWidth: 40 },
    ];

    const nodes = clusterTimelineLabels(items, scale);

    expect(nodes.map((n) => n.kind)).toEqual(["item", "item", "item"]);
    expect(nodes.map((n) => (n as { id: string }).id)).toEqual(["a", "b", "c"]);
  });

  it("merges overlapping labels into a ×N cluster", () => {
    // 7 deploys within a few pixels of each other at this zoom level.
    const scale = createScaleMapping(0, 60_000, 600); // 10 px/s
    const items: TimelineLabelInput[] = Array.from({ length: 7 }, (_, i) => ({
      id: `deploy-${i}`,
      time: i * 1000, // 1s apart → 10px apart, labels are 40px wide → overlap
      labelWidth: 40,
    }));

    const nodes = clusterTimelineLabels(items, scale);

    expect(nodes).toHaveLength(1);
    const [cluster] = nodes;
    expect(cluster.kind).toBe("cluster");
    if (cluster.kind === "cluster") {
      expect(cluster.label).toBe("×7");
      expect(cluster.ids).toEqual(items.map((i) => i.id));
    }
  });

  it("deterministically splits a cluster into separate items as zoom increases", () => {
    const items: TimelineLabelInput[] = Array.from({ length: 5 }, (_, i) => ({
      id: `d${i}`,
      time: i * 1000,
      labelWidth: 40,
    }));

    const zoomedOut = createScaleMapping(0, 4000, 40); // 0.01 px/ms → all overlap
    const clustered = clusterTimelineLabels(items, zoomedOut);
    expect(clustered).toHaveLength(1);
    expect(clustered[0].kind).toBe("cluster");

    const zoomedIn = createScaleMapping(0, 4000, 40_000); // 10 px/ms → fully apart
    const split = clusterTimelineLabels(items, zoomedIn);
    expect(split).toHaveLength(5);
    expect(split.every((n) => n.kind === "item")).toBe(true);
    expect(split.map((n) => (n as { id: string }).id)).toEqual(items.map((i) => i.id));
  });

  it("produces identical output on repeated calls at the same scale (no flicker)", () => {
    const scale = createScaleMapping(0, 10_000, 200);
    const items: TimelineLabelInput[] = [
      { id: "z", time: 9000, labelWidth: 30 },
      { id: "a", time: 100, labelWidth: 30 },
      { id: "m", time: 4500, labelWidth: 30 },
    ];

    const first = clusterTimelineLabels(items, scale);
    const second = clusterTimelineLabels(items, scale);

    expect(second).toEqual(first);
  });

  it("orders output by time then id regardless of input order", () => {
    const scale = createScaleMapping(0, 100_000, 100_000); // 1 px/ms, no overlap
    const items: TimelineLabelInput[] = [
      { id: "b", time: 2000, labelWidth: 10 },
      { id: "a", time: 1000, labelWidth: 10 },
      { id: "c", time: 3000, labelWidth: 10 },
    ];

    const nodes = clusterTimelineLabels(items, scale);

    expect(nodes.map((n) => (n as { id: string }).id)).toEqual(["a", "b", "c"]);
  });

  it("returns an empty array for no items", () => {
    const scale = createScaleMapping(0, 1000, 100);
    expect(clusterTimelineLabels([], scale)).toEqual([]);
  });

  it("carries the member time span on cluster nodes for click-to-expand", () => {
    const scale = createScaleMapping(0, 60_000, 600);
    const items: TimelineLabelInput[] = Array.from({ length: 7 }, (_, i) => ({
      id: `deploy-${i}`,
      time: i * 1000,
      labelWidth: 40,
    }));

    const [cluster] = clusterTimelineLabels(items, scale);
    if (cluster.kind !== "cluster") throw new Error("expected a cluster");
    expect(cluster.startTime).toBe(0);
    expect(cluster.endTime).toBe(6000);
  });
});

describe("clusterExpandDomain", () => {
  it("zooms to the member span plus a 25% margin on each side", () => {
    const domain = clusterExpandDomain({ startTime: 0, endTime: 6000 });
    expect(domain.domainStart).toBe(-1500);
    expect(domain.domainEnd).toBe(7500);
  });

  it("floors the resulting span at minSpanMs for a tight or zero-span cluster", () => {
    const domain = clusterExpandDomain({ startTime: 5000, endTime: 5000 });
    expect(domain.domainEnd - domain.domainStart).toBe(MIN_SPAN_MS_DEFAULT);
    const center = (domain.domainStart + domain.domainEnd) / 2;
    expect(center).toBe(5000);
  });

  it("respects a custom minSpanMs floor", () => {
    const domain = clusterExpandDomain({ startTime: 5000, endTime: 5000 }, 10_000);
    expect(domain.domainEnd - domain.domainStart).toBe(10_000);
  });
});
