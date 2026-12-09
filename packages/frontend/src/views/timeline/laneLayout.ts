/**
 * @implements WID-038
 *
 * Lane layout for the Timeline: groups items into lanes by the
 * caller-supplied `(laneKind, laneKey)` pair, then packs each lane's items
 * into the minimum number of parallel tracks so that no two time-overlapping
 * items share a track. A lane's height is driven by its track count (the
 * lane's maximum simultaneous parallelism), not by item count.
 *
 * The engine knows nothing about what it is laying out: an item is an id and
 * a time interval, and the lane it belongs to — one lane per environment, per
 * delivery source, per agent role, or anything else a caller invents — comes
 * in with the item. So deploys, incidents and agent runs are one layout
 * problem here and stay three rendering problems in the widgets
 * (TimelineCapsules), and synthetic intervals exercise the engine as fully as
 * real ones do.
 *
 * Track assignment is the classic interval-graph-coloring / "minimum meeting
 * rooms" greedy: process capsules in `(start, end, id)` order and reuse the
 * first track whose last-placed capsule ends at or before the current one's
 * start; open a new track only when none is free. This is proven optimal —
 * the resulting track count always equals the maximum number of capsules
 * simultaneously open at any instant — and, being a pure function of
 * `(items)`, it's deterministic across re-renders.
 */

/** A bare time interval — all the engine needs to know about an item to pack
 * it. Everything else about it (what it is, how it looks, what it links to)
 * stays with the caller. */
export interface TimelineInterval {
  id: string;
  /** Start time, ms epoch. */
  start: number;
  /** End time, ms epoch. Equal to `start` for an instantaneous event. */
  end: number;
}

/** A lane's identity: kind plus key. Both are opaque to the engine — it
 * neither enumerates the kinds nor interprets the keys, so lanes per
 * environment, per delivery source and per agent role are all the same
 * layout problem, declared from outside. Same key under different kinds =
 * different lanes (an environment named `payments` and a delivery source
 * named `payments` never share a row). */
export interface TimelineLaneRef {
  laneKind: string;
  laneKey: string;
}

export interface TimelineLaneCapsuleInput extends TimelineInterval, TimelineLaneRef {}

/** `T` plus the track the engine placed it on. */
export type TimelinePlacement<T extends TimelineInterval> = T & {
  /** 0-based track index within the lane; overlapping items never share one. */
  track: number;
};

export type TimelineLaneCapsulePlacement = TimelinePlacement<TimelineLaneCapsuleInput>;

export interface TimelineLane extends TimelineLaneRef {
  /** Number of parallel tracks needed — the lane's maximum simultaneous
   * overlap. 0 for a declared lane that currently holds nothing. */
  trackCount: number;
  capsules: TimelineLaneCapsulePlacement[];
}

export interface LayoutTimelineLanesOptions {
  /** Lanes declared by the caller, in render order. They come out first, in
   * exactly this order, and are returned even when no item falls in them —
   * an empty lane is still a row the widget draws, so a quiet environment or
   * an idle agent role keeps its place against the axis instead of the lanes
   * below it jumping up. Lanes seen only in `items` are appended after them,
   * ordered by kind then key. */
  lanes?: readonly TimelineLaneRef[];
}

/** Packs one lane's capsules into the minimum number of non-overlapping
 * tracks. Pure in `items`; stable sort order makes the result deterministic
 * regardless of input order. Touching capsules (one's `end` equals the
 * next's `start`) are not considered overlapping and may share a track. */
export function assignLaneTracks<T extends TimelineInterval>(
  items: readonly T[],
): TimelinePlacement<T>[] {
  const ordered = [...items].sort((a, b) => {
    if (a.start !== b.start) return a.start - b.start;
    if (a.end !== b.end) return a.end - b.end;
    return a.id.localeCompare(b.id);
  });

  // trackEnds[i] = end time of the capsule last placed on track i.
  const trackEnds: number[] = [];
  const placements: TimelinePlacement<T>[] = [];

  for (const item of ordered) {
    let track = trackEnds.findIndex((end) => end <= item.start);
    if (track === -1) {
      track = trackEnds.length;
      trackEnds.push(item.end);
    } else {
      trackEnds[track] = item.end;
    }
    placements.push({ ...item, track });
  }

  return placements;
}

/** Identity of a lane as a single map key. The separator is NUL, which can't
 * occur in a kind or key coming from the model, so two different pairs never
 * collapse onto one lane. */
function laneRefId(ref: TimelineLaneRef): string {
  return `${ref.laneKind}\u0000${ref.laneKey}`;
}

/** Groups `items` into lanes by `(laneKind, laneKey)` and lays out each
 * lane's tracks via `assignLaneTracks`. Declared `options.lanes` come first
 * in the given order — including the ones that stay empty — then the lanes
 * that only the items brought, ordered by kind then key. */
export function layoutTimelineLanes(
  items: readonly TimelineLaneCapsuleInput[],
  options: LayoutTimelineLanesOptions = {},
): TimelineLane[] {
  const byLane = new Map<string, { ref: TimelineLaneRef; items: TimelineLaneCapsuleInput[] }>();
  for (const item of items) {
    const id = laneRefId(item);
    const bucket = byLane.get(id);
    if (bucket) bucket.items.push(item);
    else byLane.set(id, { ref: { laneKind: item.laneKind, laneKey: item.laneKey }, items: [item] });
  }

  const seen = new Set<string>();
  const refsInOrder: TimelineLaneRef[] = [];
  for (const ref of options.lanes ?? []) {
    const id = laneRefId(ref);
    if (seen.has(id)) continue;
    seen.add(id);
    refsInOrder.push({ laneKind: ref.laneKind, laneKey: ref.laneKey });
  }
  const remaining = [...byLane.entries()]
    .filter(([id]) => !seen.has(id))
    .map(([, bucket]) => bucket.ref)
    .sort((a, b) => a.laneKind.localeCompare(b.laneKind) || a.laneKey.localeCompare(b.laneKey));
  refsInOrder.push(...remaining);

  return refsInOrder.map((ref) => {
    const capsules = assignLaneTracks(byLane.get(laneRefId(ref))?.items ?? []);
    const trackCount = capsules.reduce((max, c) => Math.max(max, c.track + 1), 0);
    return { laneKind: ref.laneKind, laneKey: ref.laneKey, trackCount, capsules };
  });
}

/** Pixel height for a lane given its track count. */
export function laneHeight(
  trackCount: number,
  trackHeightPx: number,
  trackGapPx = 0,
): number {
  if (trackCount <= 0) return 0;
  return trackCount * trackHeightPx + (trackCount - 1) * trackGapPx;
}

export interface LaneRowLayout {
  /** Top offset in px for each track index, in order. */
  trackTop: number[];
  /** Total lane height in px, including gaps and any per-item extra height. */
  height: number;
}

/**
 * @implements WID-038
 *
 * Row layout for a lane, generalizing `laneHeight` to variable per-track
 * height: a capsule can need extra room below it — an agent run with
 * subagent branches or parallel-call bars stacked under it — and that extra
 * height must widen its whole track so the track below is pushed down and
 * never overlapped, rather than only reserving space under that one capsule.
 * `extraHeightPx` looks up each capsule's own extra by id; a track's extra is
 * the max over the capsules placed on it. With no extras this reduces to the
 * same numbers `laneHeight`/`track * (trackHeightPx + trackGapPx)` produce.
 */
export function computeLaneRowLayout(
  lane: TimelineLane,
  trackHeightPx: number,
  trackGapPx: number,
  extraHeightPx: ReadonlyMap<string, number> = new Map(),
): LaneRowLayout {
  const perTrackExtra = new Array<number>(lane.trackCount).fill(0);
  for (const capsule of lane.capsules) {
    const extra = extraHeightPx.get(capsule.id) ?? 0;
    if (extra > perTrackExtra[capsule.track]) perTrackExtra[capsule.track] = extra;
  }

  const trackTop: number[] = [];
  let cursor = 0;
  for (let i = 0; i < lane.trackCount; i++) {
    trackTop.push(cursor);
    cursor += trackHeightPx + perTrackExtra[i];
    if (i < lane.trackCount - 1) cursor += trackGapPx;
  }

  return { trackTop, height: cursor };
}
