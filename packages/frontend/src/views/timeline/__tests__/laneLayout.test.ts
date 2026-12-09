import { describe, expect, it } from "vitest";
import {
  assignLaneTracks,
  computeLaneRowLayout,
  laneHeight,
  layoutTimelineLanes,
  type TimelineLaneCapsuleInput,
} from "../laneLayout";

describe("assignLaneTracks", () => {
  it("puts non-overlapping capsules on a single track", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 100, end: 200 },
      { id: "c", laneKind: "environment", laneKey: "prod", start: 200, end: 300 },
    ];

    const placed = assignLaneTracks(items);

    expect(placed.map((p) => p.track)).toEqual([0, 0, 0]);
  });

  it("gives fully overlapping capsules distinct tracks", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 10, end: 90 },
      { id: "c", laneKind: "environment", laneKey: "prod", start: 20, end: 80 },
    ];

    const placed = assignLaneTracks(items);
    const tracks = placed.map((p) => p.track);

    expect(new Set(tracks).size).toBe(3);
  });

  it("assigns a nested interval its own track, not the container's", () => {
    // b is wholly contained within a; a "sorted by start" pass alone would
    // wrongly free a's track the instant b starts unless containment is
    // handled — this pins that down.
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 1000 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 100, end: 200 },
    ];

    const placed = assignLaneTracks(items);
    const byId = Object.fromEntries(placed.map((p) => [p.id, p.track]));

    expect(byId.a).not.toBe(byId.b);
  });

  it("reuses a track once its capsule ends before the next one starts", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 0, end: 50 }, // overlaps a → needs its own track
      { id: "c", laneKind: "environment", laneKey: "prod", start: 60, end: 90 }, // starts after b ends → reuses b's track
    ];

    const placed = assignLaneTracks(items);
    const byId = Object.fromEntries(placed.map((p) => [p.id, p.track]));

    expect(byId.a).not.toBe(byId.b);
    expect(byId.c).toBe(byId.b);
    expect(new Set(placed.map((p) => p.track)).size).toBe(2);
  });

  it("treats a touching boundary (end == start) as non-overlapping", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 100, end: 200 },
    ];

    const placed = assignLaneTracks(items);

    expect(placed.every((p) => p.track === 0)).toBe(true);
  });

  it("handles zero-length (instantaneous) capsules without erroring", () => {
    // Zero-width intervals never overlap under the half-open-interval rule
    // (an instant has no duration to collide with another instant), so both
    // legitimately land on the same track.
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 100, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 100, end: 100 },
    ];

    const placed = assignLaneTracks(items);

    expect(placed.every((p) => p.track === 0)).toBe(true);
  });

  it("produces the same placement regardless of input order (deterministic)", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "c", laneKind: "environment", laneKey: "prod", start: 20, end: 80 },
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 100 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 10, end: 90 },
    ];

    const forward = assignLaneTracks(items);
    const shuffled = assignLaneTracks([...items].reverse());

    const sortById = (p: typeof forward) => [...p].sort((x, y) => x.id.localeCompare(y.id));
    expect(sortById(shuffled)).toEqual(sortById(forward));
  });

  it("returns an empty array for no items", () => {
    expect(assignLaneTracks([])).toEqual([]);
  });

  it("packs bare intervals that carry no lane or element information", () => {
    // The packer only ever looks at id/start/end — synthetic intervals are
    // enough to drive it, which is what keeps it free of element types.
    const placed = assignLaneTracks([
      { id: "a", start: 0, end: 100 },
      { id: "b", start: 50, end: 150 },
      { id: "c", start: 150, end: 200 },
    ]);
    const byId = Object.fromEntries(placed.map((p) => [p.id, p.track]));

    expect(byId.a).not.toBe(byId.b);
    expect(byId.c).toBe(byId.a);
  });
});

describe("layoutTimelineLanes", () => {
  it("groups capsules into one lane per laneKey (e.g. one per environment)", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "d1", laneKind: "environment", laneKey: "prod", start: 0, end: 10 },
      { id: "d2", laneKind: "environment", laneKey: "staging", start: 0, end: 10 },
      { id: "d3", laneKind: "environment", laneKey: "prod", start: 20, end: 30 },
    ];

    const lanes = layoutTimelineLanes(items);

    expect(lanes.map((l) => l.laneKey).sort()).toEqual(["prod", "staging"]);
    const prod = lanes.find((l) => l.laneKey === "prod")!;
    expect(prod.capsules.map((c) => c.id).sort()).toEqual(["d1", "d3"]);
  });

  it("sets a lane's trackCount to its maximum parallelism", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "i1", laneKind: "delivery-source", laneKey: "source-a", start: 0, end: 100 },
      { id: "i2", laneKind: "delivery-source", laneKey: "source-a", start: 10, end: 90 },
      { id: "i3", laneKind: "delivery-source", laneKey: "source-a", start: 200, end: 300 },
    ];

    const [lane] = layoutTimelineLanes(items);

    expect(lane.trackCount).toBe(2);
  });

  it("keeps agent-role lanes independent of each other's overlap", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "run1", laneKind: "agent-role", laneKey: "coder", start: 0, end: 100 },
      { id: "run2", laneKind: "agent-role", laneKey: "reviewer", start: 0, end: 100 },
    ];

    const lanes = layoutTimelineLanes(items);

    for (const lane of lanes) {
      expect(lane.trackCount).toBe(1);
    }
  });

  it("keeps the same key under two kinds as two separate lanes", () => {
    // An environment and a delivery source can legitimately share a name;
    // they are still different rows, so the lane's identity is (kind, key).
    const items: TimelineLaneCapsuleInput[] = [
      { id: "dep", laneKind: "environment", laneKey: "payments", start: 0, end: 100 },
      { id: "inc", laneKind: "delivery-source", laneKey: "payments", start: 0, end: 100 },
    ];

    const lanes = layoutTimelineLanes(items);

    expect(lanes).toHaveLength(2);
    for (const lane of lanes) {
      expect(lane.trackCount).toBe(1);
      expect(lane.capsules).toHaveLength(1);
    }
    expect(lanes.map((l) => l.laneKind)).toEqual(["delivery-source", "environment"]);
  });

  it("carries each lane's caller-supplied kind through to the lane", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "x", laneKind: "whatever-the-caller-calls-it", laneKey: "k", start: 0, end: 1 },
    ];

    const [lane] = layoutTimelineLanes(items);

    expect(lane.laneKind).toBe("whatever-the-caller-calls-it");
  });

  it("orders declared lanes as given, appending undeclared ones by kind then key", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "staging", start: 0, end: 10 },
      { id: "b", laneKind: "environment", laneKey: "prod", start: 0, end: 10 },
      { id: "c", laneKind: "environment", laneKey: "dev", start: 0, end: 10 },
      { id: "d", laneKind: "agent-role", laneKey: "coder", start: 0, end: 10 },
    ];

    const lanes = layoutTimelineLanes(items, {
      lanes: [
        { laneKind: "environment", laneKey: "prod" },
        { laneKind: "environment", laneKey: "staging" },
      ],
    });

    expect(lanes.map((l) => `${l.laneKind}/${l.laneKey}`)).toEqual([
      "environment/prod",
      "environment/staging",
      "agent-role/coder",
      "environment/dev",
    ]);
  });

  it("keeps a declared lane that has no capsules, as an empty lane", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "environment", laneKey: "prod", start: 0, end: 10 },
    ];

    const lanes = layoutTimelineLanes(items, {
      lanes: [
        { laneKind: "environment", laneKey: "prod" },
        { laneKind: "environment", laneKey: "staging" },
      ],
    });

    expect(lanes.map((l) => l.laneKey)).toEqual(["prod", "staging"]);
    expect(lanes[1]).toEqual({
      laneKind: "environment",
      laneKey: "staging",
      trackCount: 0,
      capsules: [],
    });
  });

  it("returns an empty array for no items and no declared lanes", () => {
    expect(layoutTimelineLanes([])).toEqual([]);
  });

  it("ignores a lane declared twice", () => {
    const lanes = layoutTimelineLanes([], {
      lanes: [
        { laneKind: "environment", laneKey: "prod" },
        { laneKind: "environment", laneKey: "prod" },
      ],
    });

    expect(lanes.map((l) => l.laneKey)).toEqual(["prod"]);
  });
});

describe("laneHeight", () => {
  it("scales linearly with track count", () => {
    expect(laneHeight(1, 24, 4)).toBe(24);
    expect(laneHeight(2, 24, 4)).toBe(52);
    expect(laneHeight(3, 24, 4)).toBe(80);
  });

  it("shrinks again when the lane's parallelism falls", () => {
    const busy: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "agent-role", laneKey: "coder", start: 0, end: 100 },
      { id: "b", laneKind: "agent-role", laneKey: "coder", start: 10, end: 90 },
      { id: "c", laneKind: "agent-role", laneKey: "coder", start: 20, end: 80 },
    ];
    const [busyLane] = layoutTimelineLanes(busy);
    // Same lane, same span, but the two extra concurrent runs are gone.
    const [quietLane] = layoutTimelineLanes(busy.slice(0, 1));

    expect(laneHeight(quietLane.trackCount, 24, 4)).toBeLessThan(
      laneHeight(busyLane.trackCount, 24, 4),
    );
    expect(laneHeight(quietLane.trackCount, 24, 4)).toBe(24);
  });

  it("returns 0 for an empty lane", () => {
    expect(laneHeight(0, 24, 4)).toBe(0);
  });
});

describe("computeLaneRowLayout", () => {
  it("matches laneHeight/track * (trackHeightPx + trackGapPx) with no extras", () => {
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "agent-role", laneKey: "coder", start: 0, end: 100 },
      { id: "b", laneKind: "agent-role", laneKey: "coder", start: 10, end: 90 },
    ];
    const [lane] = layoutTimelineLanes(items);

    const rowLayout = computeLaneRowLayout(lane, 20, 2);

    expect(rowLayout.trackTop).toEqual([0, 22]);
    expect(rowLayout.height).toBe(laneHeight(lane.trackCount, 20, 2));
  });

  it("widens a track by an item's extra height, pushing the next track down", () => {
    // a and b overlap → two tracks; a carries subagent branches worth 30px.
    const items: TimelineLaneCapsuleInput[] = [
      { id: "a", laneKind: "agent-role", laneKey: "coder", start: 0, end: 100 },
      { id: "b", laneKind: "agent-role", laneKey: "coder", start: 10, end: 90 },
    ];
    const [lane] = layoutTimelineLanes(items);
    const aTrack = lane.capsules.find((c) => c.id === "a")!.track;
    const bTrack = lane.capsules.find((c) => c.id === "b")!.track;

    const rowLayout = computeLaneRowLayout(lane, 20, 2, new Map([["a", 30]]));

    expect(rowLayout.trackTop[bTrack]).toBe(rowLayout.trackTop[aTrack] + 20 + 30 + 2);
    expect(rowLayout.height).toBe(20 + 30 + 2 + 20);
  });

  it("returns an empty layout for an empty lane", () => {
    const rowLayout = computeLaneRowLayout(
      { laneKind: "agent-role", laneKey: "coder", trackCount: 0, capsules: [] },
      20,
      2,
    );

    expect(rowLayout).toEqual({ trackTop: [], height: 0 });
  });
});
