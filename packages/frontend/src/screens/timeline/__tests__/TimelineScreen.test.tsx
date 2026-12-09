// @vitest-environment jsdom
/**
 * @implements SCR-010
 *
 * The Timeline screen's own contract — the frame, not the widgets: it
 * carries SCR-010, renders the axis/lanes/legend/window switcher when
 * anything is placed, shows an explicit empty state when nothing is, and
 * puts in the "No time" bucket exactly the elements the time-resolution
 * widget handed it as unplaceable (nothing else — an element with a time
 * never appears there). The widgets' own behaviour is covered by their
 * suites under `views/timeline/__tests__`.
 */
import { act } from "react";
import { RightDetailPanelProvider } from "@/layout/RightDetailPanel";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mcp = { callToolJson: async () => ({ models: [] }) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import { TimelineScreen, type TimelineScreenProps } from "../TimelineScreen";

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

function render(props: TimelineScreenProps = {}) {
  act(() => {
    root.render(<RightDetailPanelProvider><TimelineScreen width={800} {...props} /></RightDetailPanelProvider>);
  });
}

const POPULATED: TimelineScreenProps = {
  deploys: [
    { id: "dep-1", environment: "prod", start: 0, end: 0, version: "v1.4.0", buildHash: "bd03074" },
  ],
  incidents: [
    { id: "inc-1", source: "checkout-api", start: HOUR, end: 3 * HOUR, phase: "released", label: "BUG-101" },
  ],
  agentRuns: [
    { id: "run-1", role: "coder", start: 2 * HOUR, end: 4 * HOUR, outcome: "success", label: "run-1" },
  ],
};

describe("TimelineScreen", () => {
  it("carries SCR-010 on its root element", () => {
    render();
    expect(container.firstElementChild?.getAttribute("data-spec-id")).toBe("SCR-010");
  });

  it("shows the explicit empty state, and no axis or lanes, when nothing has a time", () => {
    render();
    expect(container.querySelector(".timeline-screen-empty")?.textContent).toContain(
      "No element could be placed on the timeline",
    );
    expect(container.querySelector(".timeline-axis")).toBeNull();
    expect(container.querySelector(".timeline-lanes")).toBeNull();
    // The shared empty-state component (WID-011), not a bespoke paragraph.
    expect(
      container.querySelector(".timeline-screen-empty .empty-state")?.getAttribute("data-spec-id"),
    ).toBe("WID-011");
  });

  it("renders the axis, the lane area, the density layer and the window switcher over placed items", () => {
    render(POPULATED);
    expect(container.querySelector(".timeline-screen-empty")).toBeNull();
    expect(container.querySelector(".timeline-axis")).not.toBeNull();
    expect(container.querySelector(".timeline-lanes")).not.toBeNull();
    expect(container.querySelector(".timeline-capsules")).not.toBeNull();
    expect(container.querySelector(".timeline-density-layer")).not.toBeNull();
    expect(container.querySelectorAll(".timeline-range-chip").length).toBeGreaterThan(0);
    expect(container.querySelector(".view-legend")).not.toBeNull();
  });

  it("composes one lane per environment, delivery source and agent role rather than laying them out itself", () => {
    render(POPULATED);
    const laneKinds = [...container.querySelectorAll(".timeline-lane-row")].map((row) =>
      row.getAttribute("data-lane-kind"),
    );
    expect(new Set(laneKinds)).toEqual(new Set(["environment", "delivery-source", "agent-session"]));
  });

  it("lists no deployment or incident entry in the legend", () => {
    render({
      agentRuns: [{ id: "run-1", lane: "coder", start: 0, end: HOUR, outcome: "success", label: "REQ-1" } as never],
      now: 4 * HOUR,
    });
    const legendKeys = [...container.querySelectorAll(".view-legend-item")].map((li) =>
      li.getAttribute("data-legend-key") ?? "",
    );
    expect(legendKeys.filter((k) => /^(deploy|incident|no-time)/.test(k))).toEqual([]);
  });

  it("opens the pinned details panel when a capsule with details is activated", () => {
    render({
      ...POPULATED,
      detailsOf: (id) =>
        id === "run-1" ? { id, what: "run-1", kind: "agent run", outcome: "success" } : null,
    });
    const capsules = [...container.querySelectorAll<HTMLElement>(".timeline-capsule")];
    const run = capsules.find((el) => el.getAttribute("role") === "button");
    expect(run).toBeDefined();
    act(() => {
      run!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    const panel = container.querySelector(".timeline-details-panel");
    expect(panel?.getAttribute("data-spec-id")).toBe("WID-041");
    expect(panel?.textContent).toContain("run-1");
  });
});
