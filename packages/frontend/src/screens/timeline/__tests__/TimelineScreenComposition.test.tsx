// @vitest-environment jsdom
/**
 * @implements SCR-010
 *
 * The Timeline screen as a COMPOSITION, with every child widget replaced by a
 * mock that records what it was handed. `TimelineScreen.test.tsx` asserts the
 * same screen against the real widgets; this suite asserts the other half of
 * SCR-010 — that the screen is the frame (axis, lane area, legend, window
 * switcher, empty state, "No time" bucket) and that band layout (WID-038),
 * density (WID-039), navigation (WID-040) and details (WID-041) are delegated
 * to the widgets rather than reimplemented here, while the items themselves
 * arrive already resolved from the time-resolution widget (WID-037).
 *
 * Mocking is what makes "does not duplicate the logic" checkable at all: with
 * the widgets stubbed out, any lane, tick, cluster, seam or chip still in the
 * DOM would have to be the screen's own second implementation, and any
 * gesture the screen still answered would be a handler it owns behind the
 * navigation widget's back.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TimelineAxisProps } from "@/views/timeline/TimelineAxis";
import type { TimelineCapsulesProps } from "@/views/timeline/TimelineCapsules";
import type { TimelineDensityLayerProps } from "@/views/timeline/TimelineDensityLayer";
import type { TimelineDetailsCardProps } from "@/views/timeline/TimelineDetailsCard";
import type { TimelineDetailsPanelProps } from "@/views/timeline/TimelineDetailsPanel";
import type { TimelineLanesProps } from "@/views/timeline/TimelineLanes";
import type { TimelineRangeChipsProps } from "@/views/timeline/TimelineRangeChips";
import { createScaleMapping } from "@/views/timeline/scaleMapping";
import { TimelineScreen, type TimelineScreenProps } from "../TimelineScreen";

const { widget } = vi.hoisted(() => ({
  widget: {
    axis: vi.fn(),
    lanes: vi.fn(),
    capsules: vi.fn(),
    density: vi.fn(),
    chips: vi.fn(),
    card: vi.fn(),
    panel: vi.fn(),
  },
}));

/** Last props each widget was rendered with, typed as the widget's own
 * contract so a prop the screen stops passing fails to compile here too. */
function lastProps<T>(spy: { mock: { calls: unknown[][] } }): T {
  const calls = spy.mock.calls;
  return calls[calls.length - 1][0] as T;
}

// WID-040 — the navigation widget: axis ticks, the interactive lane surface
// (wheel/drag/double-click/brush) and the preset chips of the window switcher.
vi.mock("@/views/timeline/TimelineAxis", () => ({
  TimelineAxis: (props: TimelineAxisProps) => {
    widget.axis(props);
    return <div data-widget="axis" data-spec-id="WID-040" />;
  },
}));

vi.mock("@/views/timeline/TimelineLanes", () => ({
  TimelineLanes: (props: TimelineLanesProps) => {
    widget.lanes(props);
    // The real widget hands its children the live (mid-gesture) scale; the
    // mock hands them a scale of its own so the test can tell the two apart.
    const scale = createScaleMapping(props.domainStart, props.domainEnd, props.width);
    return (
      <div data-widget="lanes" data-spec-id="WID-040">
        {typeof props.children === "function" ? props.children(scale) : props.children}
      </div>
    );
  },
}));

vi.mock("@/views/timeline/TimelineRangeChips", () => ({
  TimelineRangeChips: (props: TimelineRangeChipsProps) => {
    widget.chips(props);
    return <div data-widget="chips" data-spec-id="WID-040" />;
  },
}));

// WID-038 — the band layout. The mock renders one node per item, each with
// whatever `capsuleProps` returns for it, which is how the details widget's
// behaviour reaches a capsule in the real screen too.
vi.mock("@/views/timeline/TimelineCapsules", () => ({
  TimelineCapsules: (props: TimelineCapsulesProps) => {
    widget.capsules(props);
    const items = [
      ...(props.deploys ?? []),
      ...(props.incidents ?? []),
      ...(props.agentRuns ?? []),
    ];
    return (
      <div data-widget="capsules" data-spec-id="WID-038">
        {items.map((item) => (
          <div key={item.id} data-item-id={item.id} {...(props.capsuleProps?.(item.id) ?? {})} />
        ))}
      </div>
    );
  },
}));

// WID-039 — density: clusters and idle seams.
vi.mock("@/views/timeline/TimelineDensityLayer", () => ({
  TimelineDensityLayer: (props: TimelineDensityLayerProps) => {
    widget.density(props);
    return <div data-widget="density" data-spec-id="WID-039" />;
  },
}));

// WID-041 — the hover card and the pinned panel.
vi.mock("@/views/timeline/TimelineDetailsCard", () => ({
  TimelineDetailsCard: (props: TimelineDetailsCardProps) => {
    widget.card(props);
    return <div data-widget="details-card" data-spec-id="WID-041" />;
  },
}));

vi.mock("@/views/timeline/TimelineDetailsPanel", () => ({
  TimelineDetailsPanel: (props: TimelineDetailsPanelProps) => {
    widget.panel(props);
    return (
      <div data-widget="details-panel" data-spec-id="WID-041">
        {props.details.what}
      </div>
    );
  },
}));

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const spy of Object.values(widget)) spy.mockClear();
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
const PLOT_WIDTH_PX = 800;
const NOW = 6 * HOUR;

/** Already-resolved items, i.e. what the time-resolution widget (WID-037)
 * produces: a point deploy, a closed incident, an incident still open (no
 * `end`) and an agent run. */
const RESOLVED: TimelineScreenProps = {
  deploys: [
    { id: "dep-1", environment: "prod", start: 0, end: 0, version: "v1.4.0", buildHash: "bd03074" },
  ],
  incidents: [
    { id: "inc-1", source: "checkout-api", start: HOUR, end: 3 * HOUR, phase: "released", label: "BUG-101" },
    { id: "inc-open", source: "payments-api", start: 2 * HOUR, phase: "in_progress", label: "BUG-102" },
  ],
  agentRuns: [
    { id: "run-1", role: "coder", start: 2 * HOUR, end: 4 * HOUR, outcome: "success", label: "run-1" },
  ],
  now: NOW,
};

function render(props: TimelineScreenProps = {}) {
  act(() => {
    root.render(<RightDetailPanelProvider><TimelineScreen width={PLOT_WIDTH_PX} {...props} /></RightDetailPanelProvider>);
  });
}

function mounted(): string[] {
  return [...container.querySelectorAll<HTMLElement>("[data-widget]")].map(
    (el) => el.dataset.widget!,
  );
}

function capsule(id: string): HTMLElement {
  return container.querySelector<HTMLElement>(`[data-item-id="${id}"]`)!;
}

describe("TimelineScreen composition (SCR-010)", () => {
  it("renders the frame — axis, lane area, legend and window switcher — around the widgets", () => {
    render(RESOLVED);

    expect(container.firstElementChild?.getAttribute("data-spec-id")).toBe("SCR-010");
    // The frame's own parts: the toolbar with the window switcher and the
    // legend, and the plot area the lane widgets live in.
    expect(container.querySelector(".timeline-toolbar")).not.toBeNull();
    expect(container.querySelector(".view-legend")).not.toBeNull();
    expect(container.querySelector(".timeline-screen-plot")).not.toBeNull();
    expect(mounted()).toEqual(
      expect.arrayContaining(["chips", "axis", "lanes", "density", "capsules"]),
    );
    expect(container.querySelector(".timeline-screen-empty")).toBeNull();
  });

  it("mounts each of the five child widgets exactly once and none of them twice", () => {
    render(RESOLVED);

    // WID-037's output is the screen's input, so it is "mounted" as the items
    // the band widget was handed — asserted verbatim below.
    expect(widget.capsules).toHaveBeenCalledTimes(1); // WID-038
    expect(widget.density).toHaveBeenCalledTimes(1); // WID-039
    expect(widget.axis).toHaveBeenCalledTimes(1); // WID-040
    expect(widget.lanes).toHaveBeenCalledTimes(1); // WID-040
    expect(widget.chips).toHaveBeenCalledTimes(1); // WID-040
    // WID-041's card/panel are the closed state until hover/click.
    expect(widget.card).not.toHaveBeenCalled();
    expect(widget.panel).not.toHaveBeenCalled();
  });

  it("keeps no second implementation of lane, tick, cluster, seam or chip markup of its own", () => {
    render(RESOLVED);

    for (const widgetOwned of [
      ".timeline-lane-row",
      ".timeline-capsule",
      ".timeline-axis-tick",
      ".timeline-label-cluster",
      ".timeline-idle-seam",
      ".timeline-range-chip",
      ".timeline-lanes-brush",
    ]) {
      expect(container.querySelector(widgetOwned), widgetOwned).toBeNull();
    }
  });

  it("delegates band layout to WID-038, handing it the resolved items verbatim and the lane widget's live scale", () => {
    render({ ...RESOLVED, environmentOrder: ["prod"], sourceOrder: ["checkout-api"], roleOrder: ["coder"] });

    const props = lastProps<TimelineCapsulesProps>(widget.capsules);
    // Passed through, not recomputed: the screen never derives a start/end.
    expect(props.deploys).toEqual(RESOLVED.deploys);
    expect(props.incidents).toEqual(RESOLVED.incidents);
    expect(props.agentRuns).toEqual(RESOLVED.agentRuns);
    expect(props.environmentOrder).toEqual(["prod"]);
    expect(props.sourceOrder).toEqual(["checkout-api"]);
    expect(props.roleOrder).toEqual(["coder"]);
    // One frozen "now" for the pass, so the open incident's end agrees with
    // the data range and the legend.
    expect(props.now).toBe(NOW);
    // The scale comes from inside the navigation widget (its children
    // callback), not from a scale the screen computed beside it.
    expect(props.scale.rangeWidth).toBe(PLOT_WIDTH_PX);
    expect(props.scale.domainStart).toBe(0);
    expect(props.scale.domainEnd).toBe(NOW);
  });

  it("delegates density to WID-039, handing it every placed item's label and occupied span plus the idle threshold", () => {
    render({ ...RESOLVED, idleThresholdMs: 10 * 60 * 1000 });

    const props = lastProps<TimelineDensityLayerProps>(widget.density);
    expect(props.labels.map((l) => l.id)).toEqual(["dep-1", "inc-1", "inc-open", "run-1"]);
    expect(props.labels.every((l) => l.labelWidth > 0)).toBe(true);
    // A still-open incident occupies the axis up to "now" — otherwise the
    // idle-gap search would see a gap that is not idle at all.
    expect(props.spans).toEqual([
      { start: 0, end: 0 },
      { start: HOUR, end: 3 * HOUR },
      { start: 2 * HOUR, end: NOW },
      { start: 2 * HOUR, end: 4 * HOUR },
    ]);
    // The threshold is the widget's setting; the screen only forwards it.
    expect(props.idleThresholdMs).toBe(10 * 60 * 1000);
    expect(typeof props.onExpandCluster).toBe("function");
  });

  it("delegates navigation to WID-040 and answers every one of its window changes with the same re-render", () => {
    render(RESOLVED);

    const chips = lastProps<TimelineRangeChipsProps>(widget.chips);
    const lanes = lastProps<TimelineLanesProps>(widget.lanes);
    // Both halves of the navigation widget see the same window and the same
    // full data range; neither is told about the other.
    expect([chips.domainStart, chips.domainEnd]).toEqual([0, NOW]);
    expect([chips.fullStart, chips.fullEnd]).toEqual([0, NOW]);
    expect([lanes.domainStart, lanes.domainEnd]).toEqual([0, NOW]);
    expect([lanes.fullStart, lanes.fullEnd]).toEqual([0, NOW]);
    expect(lanes.width).toBe(PLOT_WIDTH_PX);

    // Gesture handling is the widget's: the screen owns only the window, and
    // it accepts a new one through the one `onViewportChange` contract, from
    // whichever of the three reports it — chips, lane gestures, brush.
    const window1 = { domainStart: HOUR, domainEnd: 2 * HOUR };
    act(() => chips.onViewportChange(window1));
    expect([
      lastProps<TimelineAxisProps>(widget.axis).scale.domainStart,
      lastProps<TimelineAxisProps>(widget.axis).scale.domainEnd,
    ]).toEqual([HOUR, 2 * HOUR]);

    const window2 = { domainStart: 3 * HOUR, domainEnd: 4 * HOUR };
    act(() => lastProps<TimelineLanesProps>(widget.lanes).onViewportChange(window2));
    expect([
      lastProps<TimelineCapsulesProps>(widget.capsules).scale.domainStart,
      lastProps<TimelineCapsulesProps>(widget.capsules).scale.domainEnd,
    ]).toEqual([3 * HOUR, 4 * HOUR]);

    act(() => lastProps<TimelineLanesProps>(widget.lanes).onBrushSelect!({ start: HOUR, end: 5 * HOUR }));
    expect([
      lastProps<TimelineLanesProps>(widget.lanes).domainStart,
      lastProps<TimelineLanesProps>(widget.lanes).domainEnd,
    ]).toEqual([HOUR, 5 * HOUR]);

    // Cluster-expand (WID-039) reaches the very same window contract.
    act(() =>
      lastProps<TimelineDensityLayerProps>(widget.density).onExpandCluster!({
        domainStart: 2 * HOUR,
        domainEnd: 3 * HOUR,
      }),
    );
    expect([
      lastProps<TimelineAxisProps>(widget.axis).scale.domainStart,
      lastProps<TimelineAxisProps>(widget.axis).scale.domainEnd,
    ]).toEqual([2 * HOUR, 3 * HOUR]);

    // And the screen itself answers no gesture: with the navigation widget
    // mocked away, a wheel over the plot area moves nothing.
    const before = lastProps<TimelineAxisProps>(widget.axis).scale;
    act(() => {
      container
        .querySelector(".timeline-screen-plot")!
        .dispatchEvent(new WheelEvent("wheel", { bubbles: true, deltaY: -300 }));
    });
    expect(lastProps<TimelineAxisProps>(widget.axis).scale.domainStart).toBe(before.domainStart);
    expect(lastProps<TimelineAxisProps>(widget.axis).scale.domainEnd).toBe(before.domainEnd);
    // `brushMode` is likewise forwarded, not interpreted here.
    render({ ...RESOLVED, brushMode: true });
    expect(lastProps<TimelineLanesProps>(widget.lanes).brushMode).toBe(true);
  });

  it("delegates details to WID-041: the widget's marker props ride into the band layout and its panel shows the result", () => {
    const details = { id: "run-1", what: "run-1", kind: "agent run", outcome: "success" };
    render({ ...RESOLVED, detailsOf: (id) => (id === "run-1" ? details : null) });

    // Hover/pin handling is the widget's state machine, handed to the band
    // layout through `capsuleProps` — the screen adds no handler of its own.
    const marker = capsule("run-1");
    expect(marker.getAttribute("role")).toBe("button");
    expect(marker.getAttribute("tabindex")).toBe("0");
    expect(marker.getAttribute("aria-pressed")).toBe("false");
    // An item the caller has no details for gets nothing, not a bare marker.
    expect(capsule("dep-1").getAttribute("role")).toBeNull();

    act(() => {
      marker.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(widget.panel).toHaveBeenCalled();
    expect(lastProps<TimelineDetailsPanelProps>(widget.panel).details).toEqual(details);
    expect(container.querySelector('[data-widget="details-panel"]')?.textContent).toBe("run-1");
    expect(capsule("run-1").getAttribute("aria-pressed")).toBe("true");

    // Closing goes back through the widget's own callback.
    act(() => lastProps<TimelineDetailsPanelProps>(widget.panel).onClose());
    expect(container.querySelector('[data-widget="details-panel"]')).toBeNull();
  });

  it("renders the empty state and mounts no widget at all when no item has a time", () => {
    render({ now: NOW });

    expect(container.querySelector(".timeline-screen-empty")?.textContent).toContain(
      "No element could be placed on the timeline",
    );
    expect(mounted()).toEqual([]);
    expect(widget.axis).not.toHaveBeenCalled();
    expect(widget.lanes).not.toHaveBeenCalled();
    expect(widget.capsules).not.toHaveBeenCalled();
    expect(widget.density).not.toHaveBeenCalled();
    // Nothing to switch the window over, so no window switcher either.
    expect(widget.chips).not.toHaveBeenCalled();
  });

});
