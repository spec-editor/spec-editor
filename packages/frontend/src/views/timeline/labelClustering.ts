/**
 * @implements WID-039
 *
 * Clusters overlapping Timeline labels/markers into "×N" groups. Runs in
 * the same computational layer as the rest of SCR-010 and reads screen
 * position purely through `ScaleMapping` (see scaleMapping.ts), so the
 * result always matches the current zoom/pan state.
 *
 * Determinism / no flicker: the function is pure in `(items, scale, opts)`
 * — no hidden state carried across calls — and items are always processed
 * in a fixed `(time, id)` order, so the same zoom level always yields the
 * same clusters, and a cluster only ever splits when its members' screen
 * boxes actually stop overlapping at the new scale.
 */

import type { ScaleMapping } from "./scaleMapping";
import { fitDomain, MIN_SPAN_MS_DEFAULT, type Domain } from "./viewportInteractions";

export interface TimelineLabelInput {
  id: string;
  /** Anchor time (ms epoch) for the marker/label. */
  time: number;
  /** Measured pixel width of the rendered label. */
  labelWidth: number;
}

export interface TimelineLabelItemNode {
  kind: "item";
  id: string;
  time: number;
  /** Left edge of the label's screen box, in pixels. */
  x: number;
  width: number;
}

export interface TimelineLabelClusterNode {
  kind: "cluster";
  /** Member ids, in the same stable `(time, id)` order used for clustering. */
  ids: string[];
  /** Representative time: the median member by stable order, so the same
   * cluster composition always picks the same representative. */
  time: number;
  /** Earliest member time, ms epoch — used to zoom into the cluster on expand. */
  startTime: number;
  /** Latest member time, ms epoch — used to zoom into the cluster on expand. */
  endTime: number;
  /** Left edge of the cluster's spanned screen box, in pixels. */
  x: number;
  /** Width of the spanned screen box (union of member boxes), in pixels. */
  width: number;
  label: string;
}

export type TimelineLabelNode = TimelineLabelItemNode | TimelineLabelClusterNode;

export interface ClusterTimelineLabelsOptions {
  /** Minimum required gap between two label boxes, in pixels, below which
   * they're considered overlapping and merged into a cluster. Default 0
   * (only actual overlap merges). */
  gapPx?: number;
}

/** Group `items` whose screen boxes (from `labelWidth` centered on their
 * `scale`-projected position) overlap into "×N" clusters. Returns entries in
 * ascending stable `(time, id)` order. */
export function clusterTimelineLabels(
  items: readonly TimelineLabelInput[],
  scale: ScaleMapping,
  opts: ClusterTimelineLabelsOptions = {},
): TimelineLabelNode[] {
  const gapPx = opts.gapPx ?? 0;

  const ordered = [...items].sort((a, b) => {
    if (a.time !== b.time) return a.time - b.time;
    return a.id.localeCompare(b.id);
  });

  const boxes = ordered.map((item) => {
    const center = scale.timeToPixel(item.time);
    const half = item.labelWidth / 2;
    return { item, start: center - half, end: center + half };
  });

  const nodes: TimelineLabelNode[] = [];
  let run: typeof boxes = [];
  let runEnd = -Infinity;

  const flush = () => {
    if (run.length === 0) return;
    if (run.length === 1) {
      const only = run[0];
      nodes.push({
        kind: "item",
        id: only.item.id,
        time: only.item.time,
        x: only.start,
        width: only.item.labelWidth,
      });
    } else {
      const start = Math.min(...run.map((b) => b.start));
      const end = Math.max(...run.map((b) => b.end));
      const representative = run[Math.floor((run.length - 1) / 2)];
      nodes.push({
        kind: "cluster",
        ids: run.map((b) => b.item.id),
        time: representative.item.time,
        startTime: run[0].item.time,
        endTime: run[run.length - 1].item.time,
        x: start,
        width: end - start,
        label: `×${run.length}`,
      });
    }
    run = [];
  };

  for (const box of boxes) {
    if (run.length > 0 && box.start <= runEnd + gapPx) {
      run.push(box);
      runEnd = Math.max(runEnd, box.end);
    } else {
      flush();
      run = [box];
      runEnd = box.end;
    }
  }
  flush();

  return nodes;
}

/** Domain to zoom into when a cluster is clicked ("expand on click"):
 * the cluster's member span plus a 25% margin on each side, floored at
 * `minSpanMs` via the same `fitDomain` rule used for "fit to range" so a
 * single-instant or tight cluster never collapses to a zero-width domain.
 * Re-clustering `clusterTimelineLabels` at the resulting scale is what
 * actually splits the cluster apart — this just picks where to zoom to. */
export function clusterExpandDomain(
  cluster: Pick<TimelineLabelClusterNode, "startTime" | "endTime">,
  minSpanMs: number = MIN_SPAN_MS_DEFAULT,
): Domain {
  const marginMs = (cluster.endTime - cluster.startTime) * 0.25;
  return fitDomain(cluster.startTime - marginMs, cluster.endTime + marginMs, minSpanMs);
}
