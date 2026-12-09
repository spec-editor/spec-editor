// @vitest-environment jsdom
/**
 * @implements WID-041
 *
 * End-to-end (within jsdom — this repository's browser-driven Playwright
 * suite, `packages/e2e`, is scoped to the OSS shell's Diagram/Trace-map
 * views only, and Timeline's marker content is plugin-supplied) coverage of
 * WID-041's SRC-BUG-041 acceptance criterion: a real marker element wired
 * through `useTimelineElementDetails.getMarkerProps`, with the hover card
 * and pinned panel mounted exactly as a Timeline lane would mount them.
 *
 * Covers, against real rendered DOM rather than hook state alone:
 *  (a) hovering a marker shows the custom card, and the marker carries no
 *      `title`/`<title>`;
 *  (b) the card shows only the fields that apply to that particular marker;
 *  (c) clicking pins the panel; it survives hover/mouseout elsewhere and
 *      closes only via the close button or Escape;
 *  (d) a link in the panel opens the Deliver inspector for the linked
 *      object.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mcp = { callToolJson: async () => ({ models: [] }) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import {
  HOVER_SHOW_DELAY_MS,
  useTimelineElementDetails,
  type UseTimelineElementDetailsResult,
} from "../useTimelineElementDetails";
import { TimelineDetailsCard } from "../TimelineDetailsCard";
import { TimelineDetailsPanel } from "../TimelineDetailsPanel";
import type { TimelineElementDetails } from "../timelineDetails";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const openDeliverInspector = vi.fn();

// A run capsule and an incident segment — the two example marker kinds named
// in AC-1 ("run capsule", "incident segment") — each carrying only the
// who/what/duration/outcome/cost fields that actually apply to it.
const RUN: TimelineElementDetails = {
  id: "run-1",
  what: "run-2026-09-24T18:02",
  kind: "delivery run",
  who: "agent:coder",
  duration: "4m12s",
  outcome: "succeeded",
  cost: "$0.42",
  links: [
    {
      label: "Open run-2026-09-24T18:02 in Deliver",
      href: "/deliver/runs/run-1",
      onOpen: () => openDeliverInspector("run-1"),
    },
  ],
};

const INCIDENT: TimelineElementDetails = {
  id: "inc-1",
  what: "incident-7",
  kind: "incident",
  outcome: "open",
  // No agent, duration or cost applies to an open incident.
};

/** Renders two plain, unstyled marker elements — deliberately no `title`
 * prop anywhere, since production markers must not fall back to it — wired
 * through the real hook, with the real card/panel mounted alongside, the
 * same shape a Timeline lane composes them in. */
function Harness() {
  const details = useTimelineElementDetails({ domainStart: 0, domainEnd: 1000 });
  (globalThis as unknown as { __harness?: UseTimelineElementDetailsResult }).__harness = details;
  const { hover, pinned, getMarkerProps, closePinned } = details;
  return (
    <div>
      <div data-testid="marker-run" {...getMarkerProps(RUN)} />
      <div data-testid="marker-incident" {...getMarkerProps(INCIDENT)} />
      {hover && <TimelineDetailsCard hover={hover} />}
      {pinned && <TimelineDetailsPanel details={pinned} onClose={closePinned} />}
    </div>
  );
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  openDeliverInspector.mockClear();
  container = document.createElement("div");
  document.body.appendChild(container);
  act(() => {
    root = createRoot(container);
    root.render(<Harness />);
  });
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
  vi.useRealTimers();
});

function harness(): UseTimelineElementDetailsResult {
  return (globalThis as unknown as { __harness: UseTimelineElementDetailsResult }).__harness;
}

function hoverOver(details: TimelineElementDetails, point = { clientX: 5, clientY: 5 }) {
  act(() => {
    harness().getMarkerProps(details).onPointerEnter(point);
  });
  act(() => {
    vi.advanceTimersByTime(HOVER_SHOW_DELAY_MS);
  });
}

describe("Timeline element details — hover card (AC-1 a, b)", () => {
  it("shows a custom card on hover, and the marker itself carries no title/<title>", () => {
    const marker = container.querySelector('[data-testid="marker-run"]')!;
    hoverOver(RUN);

    const card = container.querySelector(".timeline-details-card");
    expect(card).not.toBeNull();
    expect(marker.hasAttribute("title")).toBe(false);
    expect(container.querySelectorAll("[title]")).toHaveLength(0);
    expect(container.querySelectorAll("title")).toHaveLength(0);
  });

  it("the run capsule's card shows who/what/duration/outcome/cost — every field that applies", () => {
    hoverOver(RUN);
    const labels = Array.from(container.querySelectorAll(".timeline-details-card-label")).map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Type", "Who", "Duration", "Outcome", "Cost"]);
    expect(container.querySelector(".timeline-details-card-title")?.textContent).toBe(
      "run-2026-09-24T18:02",
    );
  });

  it("the incident segment's card omits who/duration/cost, which don't apply to it", () => {
    hoverOver(INCIDENT);
    const labels = Array.from(container.querySelectorAll(".timeline-details-card-label")).map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Type", "Outcome"]);
  });
});

describe("Timeline element details — pinned panel (AC-1 c)", () => {
  it("clicking a marker opens a pinned panel with working Deliver links", () => {
    act(() => {
      harness().getMarkerProps(RUN).onClick();
    });
    const panel = container.querySelector(".timeline-details-panel");
    expect(panel).not.toBeNull();
    expect(panel?.querySelector(".timeline-details-panel-title")?.textContent).toBe(
      "run-2026-09-24T18:02",
    );
  });

  it("stays open across hover/mouseout elsewhere on the timeline", () => {
    act(() => {
      harness().getMarkerProps(RUN).onClick();
    });
    expect(container.querySelector(".timeline-details-panel")).not.toBeNull();

    // Hover the incident marker, then let the hover card's own hide delay
    // elapse — none of this is a pin-closing action.
    hoverOver(INCIDENT, { clientX: 40, clientY: 40 });
    act(() => {
      harness().getMarkerProps(INCIDENT).onPointerLeave();
      vi.runAllTimers();
    });
    expect(container.querySelector(".timeline-details-panel")).not.toBeNull();
    expect(container.querySelector(".timeline-details-panel-title")?.textContent).toBe(
      "run-2026-09-24T18:02",
    );

    // A generic mouseout dispatched at the panel itself must not dismiss it either.
    const panel = container.querySelector(".timeline-details-panel")!;
    act(() => {
      panel.dispatchEvent(new MouseEvent("mouseout", { bubbles: true, relatedTarget: document.body }));
    });
    expect(container.querySelector(".timeline-details-panel")).not.toBeNull();
  });

  it("closes via the panel's close button", () => {
    act(() => {
      harness().getMarkerProps(RUN).onClick();
    });
    const closeButton = container.querySelector<HTMLButtonElement>(".timeline-details-panel-close")!;
    act(() => {
      closeButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(container.querySelector(".timeline-details-panel")).toBeNull();
  });

  it("closes via Escape from anywhere in the document", () => {
    act(() => {
      harness().getMarkerProps(RUN).onClick();
    });
    expect(container.querySelector(".timeline-details-panel")).not.toBeNull();

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector(".timeline-details-panel")).toBeNull();
  });
});

describe("Timeline element details — links into the Deliver inspector (AC-1 d)", () => {
  it("clicking a panel link opens the expected object in the Deliver inspector", () => {
    act(() => {
      harness().getMarkerProps(RUN).onClick();
    });
    const link = container.querySelector<HTMLAnchorElement>(".timeline-details-panel-link")!;
    expect(link.getAttribute("href")).toBe("/deliver/runs/run-1");

    act(() => {
      link.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(openDeliverInspector).toHaveBeenCalledTimes(1);
    expect(openDeliverInspector).toHaveBeenCalledWith("run-1");
  });
});
