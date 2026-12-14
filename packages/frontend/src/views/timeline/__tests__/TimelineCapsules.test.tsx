// @vitest-environment jsdom
/**
 * @implements WID-038
 *
 * Component-level test: mounts the real `TimelineCapsules` so what's
 * asserted on is the DOM it actually produces — one capsule element per
 * deploy/incident/agent-run, colored per capsuleColors.ts and captioned
 * per capsuleLabel.ts, laid out into lanes by laneLayout.ts (already unit
 * tested on its own in laneLayout.test.ts).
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
const scale = createScaleMapping(0, HOUR, 1000);

describe("TimelineCapsules", () => {
  it("renders one marker per deploy at its went-live moment, captioned with version and hash", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            { id: "d1", environment: "prod", start: 0, end: 10 * 60 * 1000, version: "v1.4.0", buildHash: "bd03074" },
          ]}
        />,
      );
    });

    const root_ = container.querySelector('[data-spec-id="WID-038"]');
    expect(root_).not.toBeNull();
    const lane = container.querySelector('.timeline-lane-row[data-lane-key="prod"]');
    expect(lane).not.toBeNull();
    const capsule = lane!.querySelector(".timeline-deploy-marker") as HTMLElement;
    expect(capsule).not.toBeNull();
    expect(capsule.getAttribute("aria-label")).toBe("v1.4.0 (bd03074)");
    // A marker, not a duration capsule: it sits at the went-live moment.
    expect(parseFloat(capsule.style.left)).toBeCloseTo(scale.timeToPixel(10 * 60 * 1000));
    expect(capsule.title).toBe("");
  });

  it("shortens a full build hash in the deploy caption", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            {
              id: "d1",
              environment: "ENV-local",
              start: 0,
              end: 10 * 60 * 1000,
              version: "1.4.0-dev",
              buildHash: "a6d2e938b2671988b4e081d75ad5e811726dc831",
            },
          ]}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-deploy-marker") as HTMLElement;
    expect(capsule.getAttribute("aria-label")).toBe("1.4.0-dev (a6d2e93)");
  });

  it("draws a deploy with no build duration as a visible marker", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          // start === end: the record carried no `built_at` (deploySpan.ts).
          deploys={[
            { id: "d1", environment: "ENV-local", start: 30 * 60 * 1000, end: 30 * 60 * 1000, version: "", buildHash: "bd03074" },
          ]}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-deploy-marker") as HTMLElement;
    expect(parseFloat(capsule.style.width)).toBeGreaterThan(0);
    // Versionless deploys are still identified by their build hash.
    expect(capsule.getAttribute("aria-label")).toBe("bd03074");
  });

  it("marks a deploy with no confirmed build by colour, not by a shorter caption", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            // The older writer of WID-036: neither bundle hash nor commit, so
            // the caption has no build identity to show at all.
            { id: "d1", environment: "ENV-local", start: 0, end: 10 * 60 * 1000, version: "1.4.0" },
            { id: "d2", environment: "ENV-local", start: 20 * 60 * 1000, end: 30 * 60 * 1000, version: "1.4.1", buildHash: "bd03074" },
          ]}
        />,
      );
    });

    const capsuleOf = (title: string) =>
      Array.from(container.querySelectorAll(".timeline-deploy-marker")).find(
        (c) => (c as HTMLElement).getAttribute("aria-label") === title,
      ) as HTMLElement;

    // The legend's "Deploy without a confirmed build" notation is actually
    // drawn (REQ-056), and a confirmed deploy keeps the plain deploy colour.
    const tickOf = (title: string) =>
      capsuleOf(title).querySelector(".timeline-deploy-marker-tick") as HTMLElement;
    expect(tickOf("1.4.0").style.background).toBe("var(--warning)");
    expect(tickOf("1.4.1 (bd03074)").style.background).toBe("var(--accent)");
  });

  it("puts deploys of different environments in separate environment lanes", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            { id: "d1", environment: "ENV-prod", start: 0, end: 10 * 60 * 1000, version: "1.4.0", buildHash: "bd03074" },
            { id: "d2", environment: "ENV-stage", start: 5 * 60 * 1000, end: 20 * 60 * 1000, version: "1.5.0", buildHash: "c5aac8b" },
            { id: "d3", environment: "ENV-stage", start: 30 * 60 * 1000, end: 40 * 60 * 1000, version: "1.5.1", buildHash: "9abbd93" },
          ]}
          environmentOrder={["ENV-prod", "ENV-stage"]}
        />,
      );
    });

    const lanes = Array.from(
      container.querySelectorAll('.timeline-lane-row[data-lane-kind="environment"]'),
    ) as HTMLElement[];
    expect(lanes.map((l) => l.getAttribute("data-lane-key"))).toEqual(["ENV-prod", "ENV-stage"]);

    const titlesIn = (laneKey: string) =>
      Array.from(
        container.querySelectorAll(`.timeline-lane-row[data-lane-key="${laneKey}"] .timeline-deploy-marker`),
      ).map((c) => (c as HTMLElement).getAttribute("aria-label"));

    // Every deploy sits on its own environment's lane, and nowhere else.
    expect(titlesIn("ENV-prod")).toEqual(["1.4.0 (bd03074)"]);
    expect(titlesIn("ENV-stage")).toEqual(["1.5.0 (c5aac8b)", "1.5.1 (9abbd93)"]);

    // And each lane says which environment it is, on screen.
    expect(lanes.map((l) => l.querySelector(".timeline-lane-name")?.textContent)).toEqual([
      "ENV-prod",
      "ENV-stage",
    ]);
  });

  it("gives an environment a lane row even when nothing deployed to it in view", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            { id: "d1", environment: "ENV-prod", start: 0, end: 10 * 60 * 1000, version: "1.4.0", buildHash: "bd03074" },
          ]}
          environmentOrder={["ENV-prod", "ENV-stage"]}
        />,
      );
    });

    const quiet = container.querySelector(
      '.timeline-lane-row[data-lane-kind="environment"][data-lane-key="ENV-stage"]',
    ) as HTMLElement;
    expect(quiet).not.toBeNull();
    expect(quiet.getAttribute("data-lane-empty")).toBe("true");
  });

  it("stacks deploy markers whose captions would collide on separate tracks", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          deploys={[
            { id: "d1", environment: "ENV-local", start: 0, end: 10 * 60 * 1000, version: "1.4.0", buildHash: "bd03074" },
            // Built while the previous deploy was still going live.
            { id: "d2", environment: "ENV-local", start: 5 * 60 * 1000, end: 15 * 60 * 1000, version: "1.4.1", buildHash: "c5aac8b" },
          ]}
        />,
      );
    });

    const lane = container.querySelector(
      '.timeline-lane-row[data-lane-kind="environment"][data-lane-key="ENV-local"]',
    ) as HTMLElement;
    const capsules = Array.from(lane.querySelectorAll(".timeline-deploy-marker")) as HTMLElement[];
    expect(capsules).toHaveLength(2);
    // Different tracks — the two capsules cannot be drawn over one another.
    expect(new Set(capsules.map((c) => c.style.top)).size).toBe(2);
    // …and the lane grew tall enough to hold both.
    const bottom = Math.max(
      ...capsules.map((c) => parseFloat(c.style.top) + parseFloat(c.style.height)),
    );
    expect(parseFloat(lane.style.height)).toBeGreaterThanOrEqual(bottom);
  });

  it("colors an incident by phase and spans it from open to close", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          incidents={[
            { id: "i1", source: "checkout-api", start: 0, end: 20 * 60 * 1000, phase: "released", label: "BUG-1" },
          ]}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    expect(capsule.style.background).toBe("var(--success)");
  });

  it("puts incidents of different delivery sources in separate source lanes, each colored by its own phase", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          incidents={[
            { id: "i1", source: "checkout-api", start: 0, end: 10 * 60 * 1000, phase: "released", label: "BUG-1" },
            { id: "i2", source: "payments-api", start: 5 * 60 * 1000, end: 20 * 60 * 1000, phase: "in_progress", label: "BUG-2" },
            { id: "i3", source: "payments-api", start: 30 * 60 * 1000, end: 40 * 60 * 1000, phase: "incoming", label: "BUG-3" },
          ]}
        />,
      );
    });

    const lanes = Array.from(
      container.querySelectorAll('.timeline-lane-row[data-lane-kind="delivery-source"]'),
    ) as HTMLElement[];
    expect(lanes.map((l) => l.getAttribute("data-lane-key"))).toEqual(["checkout-api", "payments-api"]);

    const capsuleIn = (laneKey: string, title: string) =>
      Array.from(
        container.querySelectorAll(`.timeline-lane-row[data-lane-key="${laneKey}"] .timeline-capsule`),
      ).find((c) => (c as HTMLElement).getAttribute("aria-label") === title) as HTMLElement | undefined;

    // Each incident sits in its own source's lane, and nowhere else.
    expect(capsuleIn("checkout-api", "BUG-1")!.style.background).toBe("var(--success)");
    expect(capsuleIn("payments-api", "BUG-2")!.style.background).toBe("var(--warning)");
    expect(capsuleIn("payments-api", "BUG-3")!.style.background).toBe("var(--error)");
    expect(capsuleIn("payments-api", "BUG-1")).toBeUndefined();
    expect(capsuleIn("checkout-api", "BUG-2")).toBeUndefined();

    // Each source lane says which source it is, so the split is readable on
    // screen and not only in the DOM's lane key.
    expect(lanes.map((l) => l.querySelector(".timeline-lane-name")?.textContent)).toEqual([
      "checkout-api",
      "payments-api",
    ]);
  });

  it("stretches a still-open incident to the window's right edge and marks its end as open", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          // No `end`: the incident has not been closed. `now` is past the
          // window, so the segment must reach the right boundary.
          incidents={[{ id: "i1", source: "checkout-api", start: 30 * 60 * 1000, phase: "in_progress", label: "BUG-9" }]}
          now={2 * HOUR}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    expect(capsule.getAttribute("data-open-ended")).toBe("true");
    const left = parseFloat(capsule.style.left);
    // 30 min into a 1h/1000px domain, running to the 1000px right edge.
    expect(left).toBeCloseTo(500, 5);
    expect(left + parseFloat(capsule.style.width)).toBeCloseTo(scale.rangeWidth, 5);
  });

  it("ends an open incident's segment at now when now falls inside the window", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          incidents={[{ id: "i1", source: "checkout-api", start: 0, phase: "in_progress", label: "BUG-9" }]}
          now={15 * 60 * 1000}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    // A quarter of the 1h/1000px domain — not the full width.
    expect(parseFloat(capsule.style.width)).toBeCloseTo(250, 5);
  });

  it("keeps a closed incident's segment between its open and close times, with no open end", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          incidents={[
            { id: "i1", source: "checkout-api", start: 15 * 60 * 1000, end: 30 * 60 * 1000, phase: "closed", label: "BUG-8" },
          ]}
          now={2 * HOUR}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    expect(capsule.getAttribute("data-open-ended")).toBeNull();
    expect(parseFloat(capsule.style.left)).toBeCloseTo(250, 5);
    expect(parseFloat(capsule.style.width)).toBeCloseTo(250, 5);
  });

  it("gives an open incident its own track so a later incident of the same source is not overlapped", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          incidents={[
            // Still open from minute 10 → occupies the lane to the right edge.
            { id: "i1", source: "checkout-api", start: 10 * 60 * 1000, phase: "in_progress", label: "BUG-9" },
            { id: "i2", source: "checkout-api", start: 20 * 60 * 1000, end: 30 * 60 * 1000, phase: "released", label: "BUG-10" },
          ]}
          now={2 * HOUR}
        />,
      );
    });

    const capsules = Array.from(container.querySelectorAll(".timeline-capsule")) as HTMLElement[];
    expect(capsules).toHaveLength(2);
    expect(new Set(capsules.map((c) => c.style.top)).size).toBe(2);
  });

  it("colors an agent run by outcome, including stopped_* by prefix", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            { id: "r1", role: "coder", start: 0, end: 5 * 60 * 1000, outcome: "stopped_stall", label: "run-1" },
          ]}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    expect(capsule.style.background).toBe("var(--warning)");
  });

  // @implements WID-037
  it("styles aborted and lost agent run capsules distinctly with outcome and abort reason", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r-aborted",
              role: "devops",
              start: 0,
              end: 20 * 60 * 1000,
              outcome: "aborted",
              reason: "loop_down",
              label: "deploy-test",
            },
            {
              id: "r-lost",
              role: "coder",
              start: 25 * 60 * 1000,
              end: 45 * 60 * 1000,
              outcome: "lost",
              label: "dead-loop",
            },
          ]}
        />,
      );
    });

    const aborted = container.querySelector('.timeline-capsule[data-outcome="aborted"]') as HTMLElement;
    const lost = container.querySelector('.timeline-capsule[data-outcome="lost"]') as HTMLElement;
    expect(aborted).not.toBeNull();
    expect(lost).not.toBeNull();
    expect(aborted.style.background).toBe("var(--run-aborted)");
    expect(lost.style.background).toBe("var(--run-lost)");
    expect(aborted.getAttribute("aria-label")).toBe("deploy-test · aborted (loop_down)");
    expect(aborted.textContent).toContain("aborted (loop_down)");
    expect(lost.getAttribute("aria-label")).toBe("dead-loop · lost");
    expect(lost.textContent).toContain("lost");
  });

  it("truncates the caption on a narrow capsule instead of overflowing it", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            // 30s out of a 1h/1000px domain is ~8px wide — too narrow for the full label.
            { id: "r1", role: "coder", start: 0, end: 30 * 1000, outcome: "success", label: "a-very-long-run-label" },
          ]}
        />,
      );
    });

    const capsule = container.querySelector(".timeline-capsule") as HTMLElement;
    expect(capsule.textContent!.length).toBeLessThan("a-very-long-run-label".length);
    // Full text stays available via aria-label (no browser title, WID-041).
    expect(capsule.getAttribute("aria-label")).toBe("a-very-long-run-label");
  });

  it("gives overlapping runs on the same role distinct tracks (no visual overlap)", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            { id: "r1", role: "coder", start: 0, end: 10 * 60 * 1000, outcome: "success", label: "run-1" },
            { id: "r2", role: "coder", start: 60 * 1000, end: 5 * 60 * 1000, outcome: "success", label: "run-2" },
          ]}
        />,
      );
    });

    const capsules = Array.from(container.querySelectorAll(".timeline-capsule")) as HTMLElement[];
    expect(capsules).toHaveLength(2);
    const tops = capsules.map((c) => c.style.top);
    expect(new Set(tops).size).toBe(2);
  });

  it("draws a subagent call as a branch anchored at its own start, dropped from the parent capsule", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r1",
              role: "coder",
              start: 0,
              end: 10 * 60 * 1000,
              outcome: "success",
              label: "run-1",
              subagentCalls: [{ id: "s1", start: 2 * 60 * 1000, end: 4 * 60 * 1000, outcome: "success", label: "sub-1" }],
            },
          ]}
        />,
      );
    });

    const parent = container.querySelector(".timeline-capsule") as HTMLElement;
    const branch = container.querySelector(".timeline-subagent-branch") as HTMLElement;
    const bar = container.querySelector(".timeline-subagent-bar") as HTMLElement;
    expect(branch).not.toBeNull();
    expect(bar).not.toBeNull();
    expect(bar.getAttribute("data-parent-run-id")).toBe("r1");
    // The branch drops straight down from the parent's bottom edge, at the
    // call's own start time — the "clock" anchor point.
    expect(branch.style.left).toBe(bar.style.left);
    expect(parseFloat(branch.style.top)).toBe(parseFloat(parent.style.top) + parseFloat(parent.style.height));
    expect(parseFloat(bar.style.top)).toBeGreaterThan(parseFloat(branch.style.top));
  });

  it("gives parallel (time-overlapping) subagent calls distinct stacked bars", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r1",
              role: "coder",
              start: 0,
              end: 10 * 60 * 1000,
              outcome: "success",
              label: "run-1",
              subagentCalls: [
                { id: "s1", start: 0, end: 5 * 60 * 1000, outcome: "success" },
                { id: "s2", start: 60 * 1000, end: 3 * 60 * 1000, outcome: "success" },
              ],
            },
          ]}
        />,
      );
    });

    const bars = Array.from(container.querySelectorAll(".timeline-subagent-bar")) as HTMLElement[];
    expect(bars).toHaveLength(2);
    expect(new Set(bars.map((b) => b.style.top)).size).toBe(2);
  });

  it("clamps a subagent call that outruns its parent to the run's own bounds, with an open end", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r1",
              role: "coder",
              start: 0,
              end: 5 * 60 * 1000,
              outcome: "success",
              label: "run-1",
              // The parent's run/end was written before the child's: the call's
              // recorded end (20min) is past the run's (5min).
              subagentCalls: [{ id: "s1", start: 60 * 1000, end: 20 * 60 * 1000, outcome: "success" }],
            },
            // Next run of the same role, on the same track (r1 ends before it
            // starts) — an unclamped bar would reach into its branch area.
            { id: "r2", role: "coder", start: 10 * 60 * 1000, end: 15 * 60 * 1000, outcome: "success", label: "run-2" },
          ]}
        />,
      );
    });

    const parent = Array.from(container.querySelectorAll(".timeline-capsule")).find(
      (c) => (c as HTMLElement).getAttribute("aria-label") === "run-1",
    ) as HTMLElement;
    const bar = container.querySelector(".timeline-subagent-bar") as HTMLElement;
    const parentRight = parseFloat(parent.style.left) + parseFloat(parent.style.width);
    expect(parseFloat(bar.style.left) + parseFloat(bar.style.width)).toBeLessThanOrEqual(parentRight);
    // The end drawn is the parent's, not the call's, so it is marked open.
    expect(bar.getAttribute("data-open-ended")).toBe("true");
  });

  it("stacks two overrunning parallel calls on separate bars after clamping", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r1",
              role: "coder",
              start: 0,
              end: 5 * 60 * 1000,
              outcome: "success",
              label: "run-1",
              // Both run past the parent's end: clamping must not collapse them
              // onto one track — they were parallel and stay parallel.
              subagentCalls: [
                { id: "s1", start: 60 * 1000, end: 20 * 60 * 1000, outcome: "success" },
                { id: "s2", start: 2 * 60 * 1000, end: 30 * 60 * 1000, outcome: "failed" },
              ],
            },
          ]}
        />,
      );
    });

    const bars = Array.from(container.querySelectorAll(".timeline-subagent-bar")) as HTMLElement[];
    expect(bars).toHaveLength(2);
    expect(new Set(bars.map((b) => b.style.top)).size).toBe(2);
  });

  it("widens the role lane so a run's subagent bars never overlap a time-overlapping run on the next track", () => {
    act(() => {
      root.render(
        <TimelineCapsules
          scale={scale}
          agentRuns={[
            {
              id: "r1",
              role: "coder",
              start: 0,
              end: 5 * 60 * 1000,
              outcome: "success",
              label: "run-1",
              subagentCalls: [{ id: "s1", start: 60 * 1000, end: 2 * 60 * 1000, outcome: "success" }],
            },
            // Fully overlaps r1 in time → forced onto a separate track,
            // directly below r1's row including its subagent bar.
            { id: "r2", role: "coder", start: 0, end: 5 * 60 * 1000, outcome: "success", label: "run-2" },
          ]}
        />,
      );
    });

    const capsules = Array.from(container.querySelectorAll(".timeline-capsule")) as HTMLElement[];
    const r2 = capsules.find((c) => c.getAttribute("aria-label") === "run-2")!;
    const bar = container.querySelector(".timeline-subagent-bar") as HTMLElement;
    expect(parseFloat(r2.style.top)).toBeGreaterThanOrEqual(
      parseFloat(bar.style.top) + parseFloat(bar.style.height),
    );
  });
});
