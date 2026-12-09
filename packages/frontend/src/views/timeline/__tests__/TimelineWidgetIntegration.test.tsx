// @vitest-environment jsdom
/**
 * @implements WID-038
 *
 * Integration coverage of WID-038's AC-1 against one realistic, mixed
 * dataset (the shape a real project produces: several environments,
 * incidents from several delivery sources, and parallel agent runs with
 * subagent branches) instead of the single-item scenarios in
 * TimelineCapsules.test.tsx. Asserts, on the real rendered DOM:
 *  - all three lane kinds (environment / delivery source / agent session) are
 *    present at once, one lane per key;
 *  - runs and incidents render as duration capsules (non-zero, duration-scaled
 *    width); deploys render as markers captioned with version/build hash;
 *  - subagent branches and parallel-call thin bars are visible under a run
 *    with concurrent subagent calls;
 *  - no two capsules rendered into the same lane geometrically overlap
 *    (axis-aligned bounding-box check over every pair), which is what "lane
 *    height grows with parallelism" is for.
 *
 * WID-037 (resolving each element's time, including folding incident/updated
 * into the "first incident/* event" rule so an incident never falls into "No
 * time") is a separate, currently-blocked widget — see
 * aspects/user_interface/SEC-001/SCR-010/WID-037.md. This suite only covers
 * WID-038, which takes already-resolved `start`/`end` as input.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mcp = { callToolJson: async () => ({ models: [] }) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));
import { TimelineCapsules } from "../TimelineCapsules";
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

const HOUR = 60 * 60 * 1000;
const DAY = 24 * HOUR;
const scale = createScaleMapping(0, DAY, 2000);

// A realistic mixed dataset: two environments, three delivery sources, three
// agent roles, with genuine overlap so lane packing actually has work to do.
const DEPLOYS = [
  { id: "dep-prod-1", environment: "prod", start: 0, end: 0, version: "v1.3.9", buildHash: "a1b2c3d" },
  { id: "dep-prod-2", environment: "prod", start: 6 * HOUR, end: 6 * HOUR, version: "v1.4.0", buildHash: "bd03074" },
  { id: "dep-staging-1", environment: "staging", start: 2 * HOUR, end: 2 * HOUR, version: "v1.4.0-rc1" },
];

const INCIDENTS = [
  { id: "inc-checkout-1", source: "checkout-api", start: HOUR, end: 3 * HOUR, phase: "released", label: "BUG-101" },
  { id: "inc-payments-1", source: "payments-api", start: 2 * HOUR, end: 2 * HOUR + 30 * 60 * 1000, phase: "testing", label: "BUG-102" },
  { id: "inc-payments-2", source: "payments-api", start: 2.2 * HOUR, end: 5 * HOUR, phase: "incoming", label: "BUG-103" },
  { id: "inc-search-1", source: "search-api", start: 8 * HOUR, end: 9 * HOUR, phase: "released", label: "BUG-104" },
];

const AGENT_RUNS = [
  {
    id: "run-coder-1",
    role: "coder",
    start: 0,
    end: 2 * HOUR,
    outcome: "success",
    label: "run-coder-1",
    subagentCalls: [
      { id: "sub-1", start: 10 * 60 * 1000, end: 40 * 60 * 1000, outcome: "success", label: "lint" },
      { id: "sub-2", start: 20 * 60 * 1000, end: 50 * 60 * 1000, outcome: "success", label: "typecheck" },
    ],
  },
  // Fully overlaps run-coder-1 on the same role → forced onto its own track.
  { id: "run-coder-2", role: "coder", start: HOUR, end: 1.5 * HOUR, outcome: "stopped_stall", label: "run-coder-2" },
  { id: "run-reviewer-1", role: "reviewer", start: 2 * HOUR, end: 3 * HOUR, outcome: "failed", label: "run-reviewer-1" },
  { id: "run-analyst-1", role: "analyst", start: 4 * HOUR, end: 5 * HOUR, outcome: "success", label: "run-analyst-1" },
];

function renderRealisticTimeline() {
  act(() => {
    root.render(
      <TimelineCapsules scale={scale} deploys={DEPLOYS} incidents={INCIDENTS} agentRuns={AGENT_RUNS} />,
    );
  });
}

interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

function rect(el: HTMLElement): Rect {
  return {
    left: parseFloat(el.style.left),
    top: parseFloat(el.style.top),
    width: parseFloat(el.style.width),
    height: parseFloat(el.style.height),
  };
}

function rectsOverlap(a: Rect, b: Rect): boolean {
  return a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height;
}

describe("Timeline widget on a realistic dataset (WID-038 AC-1)", () => {
  it("lays out one lane per environment, per delivery source, and per agent role — all three kinds at once", () => {
    renderRealisticTimeline();

    const allLanes = Array.from(container.querySelectorAll(".timeline-lane-row")) as HTMLElement[];
    const laneKeys = allLanes.map((l) => l.getAttribute("data-lane-key"));

    // Environment lanes (deploys).
    expect(laneKeys).toEqual(expect.arrayContaining(["prod", "staging"]));
    // Delivery-source lanes (incidents).
    expect(laneKeys).toEqual(expect.arrayContaining(["checkout-api", "payments-api", "search-api"]));
    // Agent-role lanes (runs).
    expect(laneKeys).toEqual(expect.arrayContaining(["coder", "reviewer", "analyst"]));
    // One lane per distinct key across the three groups — no duplicates, no drops.
    expect(new Set(laneKeys).size).toBe(8);
  });

  it("renders every run as a duration capsule and every deploy as a captioned marker", () => {
    renderRealisticTimeline();

    const capsules = Array.from(container.querySelectorAll(".timeline-capsule")) as HTMLElement[];
    // incidents(4) + runs(4)
    expect(capsules).toHaveLength(8);
    for (const capsule of capsules) {
      const width = parseFloat(capsule.style.width);
      expect(width).toBeGreaterThan(0);
    }

    // Deploys are markers with a version/hash caption, one per deploy.
    const markers = Array.from(container.querySelectorAll(".timeline-deploy-marker")) as HTMLElement[];
    expect(markers).toHaveLength(3);
    const instantDeploy = markers.find((c) => c.getAttribute("aria-label")!.startsWith("v1.3.9"))!;
    expect(instantDeploy.querySelector(".timeline-deploy-marker-label")?.textContent).toMatch(/^v1\.3\.9/);

    // A multi-hour run is scaled by its actual duration.
    const longRun = capsules.find((c) => c.getAttribute("aria-label") === "run-coder-1")!;
    expect(parseFloat(longRun.style.width)).toBeGreaterThan(4);
  });

  it("shows subagent branches and stacked thin bars for parallel calls under a run", () => {
    renderRealisticTimeline();

    const branches = Array.from(container.querySelectorAll(".timeline-subagent-branch")) as HTMLElement[];
    const bars = Array.from(container.querySelectorAll(".timeline-subagent-bar")) as HTMLElement[];
    // run-coder-1 has two time-overlapping subagent calls (sub-1, sub-2).
    expect(branches).toHaveLength(2);
    expect(bars).toHaveLength(2);
    expect(bars.every((b) => b.getAttribute("data-parent-run-id") === "run-coder-1")).toBe(true);

    // Parallel calls land on distinct stacked bars, not the same row.
    expect(new Set(bars.map((b) => b.style.top)).size).toBe(2);

    // Every bar sits strictly below its branch's connector, which itself
    // drops from below the parent capsule.
    const parent = Array.from(container.querySelectorAll(".timeline-capsule")).find(
      (c) => (c as HTMLElement).getAttribute("aria-label") === "run-coder-1",
    ) as HTMLElement;
    const parentRect = rect(parent);
    for (const branch of branches) {
      expect(parseFloat(branch.style.top)).toBeGreaterThanOrEqual(parentRect.top + parentRect.height);
    }
    for (const bar of bars) {
      const barTop = parseFloat(bar.style.top);
      const matchingBranch = branches.find((b) => b.style.left === bar.style.left)!;
      expect(barTop).toBeGreaterThan(parseFloat(matchingBranch.style.top));
    }
  });

  it("never geometrically overlaps two capsules placed in the same lane (bounding-box check)", () => {
    renderRealisticTimeline();

    const lanes = Array.from(container.querySelectorAll(".timeline-lane-row")) as HTMLElement[];
    expect(lanes.length).toBeGreaterThan(0);

    let checkedPairs = 0;
    for (const lane of lanes) {
      const capsules = Array.from(lane.querySelectorAll(":scope > .timeline-capsule")) as HTMLElement[];
      for (let i = 0; i < capsules.length; i++) {
        for (let j = i + 1; j < capsules.length; j++) {
          checkedPairs++;
          expect(rectsOverlap(rect(capsules[i]), rect(capsules[j]))).toBe(false);
        }
      }
    }
    // Sanity check that the test actually exercised overlap-prone lanes
    // (payments-api and coder both carry multiple time-overlapping items).
    expect(checkedPairs).toBeGreaterThan(0);
  });

  it("grows a lane's height with its maximum parallelism instead of clipping overlapping capsules", () => {
    renderRealisticTimeline();

    const paymentsLane = container.querySelector('.timeline-lane-row[data-lane-key="payments-api"]') as HTMLElement;
    const coderLane = container.querySelector('.timeline-lane-row[data-lane-key="coder"]') as HTMLElement;
    const reviewerLane = container.querySelector('.timeline-lane-row[data-lane-key="reviewer"]') as HTMLElement;

    // payments-api has two overlapping incidents → 2 tracks, taller than a
    // single-track lane like reviewer (one run, no overlap).
    expect(parseFloat(paymentsLane.style.height)).toBeGreaterThan(parseFloat(reviewerLane.style.height));
    // coder has two overlapping runs, and the first also grows extra height
    // for its subagent bars, so it is the tallest lane of all.
    expect(parseFloat(coderLane.style.height)).toBeGreaterThan(parseFloat(paymentsLane.style.height));
  });
});
