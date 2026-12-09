// @vitest-environment jsdom
/**
 * @implements WID-039
 *
 * Component-level test: mounts the real `TimelineDensityLayer` so the AC-1
 * scenario is checked against actual rendered DOM rather than just the
 * pure functions underneath it — seven close deploys collapse into a "×7"
 * cluster with no overlapping label boxes, zooming in re-expands it into
 * seven separate labels, an idle stretch past the threshold collapses into
 * a captioned seam, and the threshold is configurable. Complements the pure
 * function coverage in labelClustering.test.ts, idleGaps.test.ts and
 * labelCollisionSweep.test.ts.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { TimelineDensityLayer } from "../TimelineDensityLayer";
import { createScaleMapping } from "../scaleMapping";
import type { TimelineLabelInput } from "../labelClustering";
import type { TimelineIdleSpanInput } from "../idleGaps";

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

function boxOf(el: Element): { left: number; width: number } {
  const style = (el as HTMLElement).style;
  return { left: parseFloat(style.left), width: parseFloat(style.width) };
}

function assertNoOverlap(elements: readonly Element[]): void {
  const boxes = [...elements].map(boxOf).sort((a, b) => a.left - b.left);
  for (let i = 1; i < boxes.length; i++) {
    expect(boxes[i].left).toBeGreaterThanOrEqual(boxes[i - 1].left + boxes[i - 1].width - 1e-6);
  }
}

const SEVEN_DEPLOYS: TimelineLabelInput[] = Array.from({ length: 7 }, (_, i) => ({
  id: `deploy-${i}`,
  time: i * 1000,
  labelWidth: 40,
}));

describe("TimelineDensityLayer", () => {
  it("collapses seven close deploys into one ×7 cluster with no overlapping labels", () => {
    const scale = createScaleMapping(0, 60_000, 600); // zoomed out: 10 px/s
    act(() => {
      root.render(<TimelineDensityLayer scale={scale} labels={SEVEN_DEPLOYS} spans={[]} />);
    });

    const clusters = Array.from(container.querySelectorAll(".timeline-label-cluster"));
    const items = Array.from(container.querySelectorAll(".timeline-label-item"));
    expect(clusters).toHaveLength(1);
    expect(items).toHaveLength(0);
    expect(clusters[0].textContent).toBe("×7");
    assertNoOverlap([...clusters, ...items]);
  });

  it("expands the cluster into seven separate, non-overlapping labels when zoomed in", () => {
    const scale = createScaleMapping(0, 60_000, 60_000); // zoomed in: 1000 px/s, fully apart
    act(() => {
      root.render(<TimelineDensityLayer scale={scale} labels={SEVEN_DEPLOYS} spans={[]} />);
    });

    const clusters = container.querySelectorAll(".timeline-label-cluster");
    const items = Array.from(container.querySelectorAll(".timeline-label-item"));
    expect(clusters).toHaveLength(0);
    expect(items).toHaveLength(7);
    assertNoOverlap(items);
  });

  it("re-clusters as the same mounted instance is zoomed, with no stale DOM left behind", () => {
    const zoomedOut = createScaleMapping(0, 60_000, 600);
    act(() => {
      root.render(<TimelineDensityLayer scale={zoomedOut} labels={SEVEN_DEPLOYS} spans={[]} />);
    });
    expect(container.querySelectorAll(".timeline-label-cluster")).toHaveLength(1);

    const zoomedIn = createScaleMapping(0, 60_000, 60_000);
    act(() => {
      root.render(<TimelineDensityLayer scale={zoomedIn} labels={SEVEN_DEPLOYS} spans={[]} />);
    });
    expect(container.querySelectorAll(".timeline-label-cluster")).toHaveLength(0);
    expect(container.querySelectorAll(".timeline-label-item")).toHaveLength(7);
  });

  it("collapses an idle stretch over the default 30-minute threshold into a captioned seam", () => {
    const HOUR = 60 * 60_000;
    const scale = createScaleMapping(0, 2 * HOUR, 1200);
    const spans: TimelineIdleSpanInput[] = [{ start: 0, end: 10 * 60_000 }]; // leaves a 1h50 idle stretch
    act(() => {
      root.render(<TimelineDensityLayer scale={scale} labels={[]} spans={spans} />);
    });

    const seams = container.querySelectorAll(".timeline-idle-seam");
    expect(seams).toHaveLength(1);
    expect(seams[0].getAttribute("title")).toContain("skipped");
  });

  it("does not collapse an idle stretch at or under the configured threshold", () => {
    const scale = createScaleMapping(0, 40 * 60_000, 800);
    const spans: TimelineIdleSpanInput[] = [{ start: 0, end: 10 * 60_000 }]; // exactly 30 min idle after
    act(() => {
      root.render(
        <TimelineDensityLayer scale={scale} labels={[]} spans={spans} idleThresholdMs={30 * 60_000} />,
      );
    });
    expect(container.querySelectorAll(".timeline-idle-seam")).toHaveLength(0);
  });

  it("honors a configurable idle threshold", () => {
    const scale = createScaleMapping(0, 20 * 60_000, 800);
    const spans: TimelineIdleSpanInput[] = [{ start: 0, end: 5 * 60_000 }]; // 15 min idle after

    act(() => {
      root.render(
        <TimelineDensityLayer scale={scale} labels={[]} spans={spans} idleThresholdMs={30 * 60_000} />,
      );
    });
    expect(container.querySelectorAll(".timeline-idle-seam")).toHaveLength(0);

    act(() => {
      root.render(
        <TimelineDensityLayer scale={scale} labels={[]} spans={spans} idleThresholdMs={10 * 60_000} />,
      );
    });
    expect(container.querySelectorAll(".timeline-idle-seam")).toHaveLength(1);
  });

  it("zooms into a cluster's member span when it is clicked", () => {
    const scale = createScaleMapping(0, 60_000, 600);
    let expandedDomain: { domainStart: number; domainEnd: number } | undefined;
    act(() => {
      root.render(
        <TimelineDensityLayer
          scale={scale}
          labels={SEVEN_DEPLOYS}
          spans={[]}
          onExpandCluster={(domain) => {
            expandedDomain = domain;
          }}
        />,
      );
    });

    const button = container.querySelector(".timeline-label-cluster") as HTMLButtonElement;
    act(() => {
      button.click();
    });

    expect(expandedDomain).toBeDefined();
    expect(expandedDomain!.domainStart).toBeLessThan(0);
    expect(expandedDomain!.domainEnd).toBeGreaterThan(6000);
  });
});
