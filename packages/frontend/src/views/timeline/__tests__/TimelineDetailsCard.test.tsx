// @vitest-environment jsdom
/**
 * @implements WID-041
 *
 * Component-level test: mounts the real `TimelineDetailsCard` (not just its
 * pure `renderDetailFields` helper, which `timelineDetails.test.ts` already
 * covers) so the DOM it actually produces is what's asserted on — in
 * particular that no `title`/`<title>` attribute is anywhere in its tree,
 * which a unit test on the pure function alone couldn't show.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mcp = { callToolJson: async () => ({ models: [] }) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import { TimelineDetailsCard } from "../TimelineDetailsCard";
import type { TimelineHoverState } from "../useTimelineElementDetails";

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

function render(hover: TimelineHoverState) {
  act(() => {
    root.render(<TimelineDetailsCard hover={hover} />);
  });
}

describe("TimelineDetailsCard", () => {
  it("renders a custom card, not a native title tooltip", () => {
    render({
      details: { id: "run-1", what: "run-2026-09-24T18:02", kind: "delivery" },
      x: 10,
      y: 20,
    });
    const card = container.querySelector(".timeline-details-card");
    expect(card).not.toBeNull();
    expect(card?.getAttribute("role")).toBe("tooltip");
    expect(card?.getAttribute("data-spec-id")).toBe("WID-041");

    // The whole point of this widget: no element anywhere in its tree (or
    // the document) carries a `title` attribute, and there is no `<title>`
    // tag — a browser-native tooltip is not what's showing this content.
    expect(container.querySelectorAll("[title]")).toHaveLength(0);
    expect(container.querySelectorAll("title")).toHaveLength(0);
  });

  it("shows only the fields that apply to the hovered element", () => {
    render({
      details: { id: "run-1", what: "run-2026-09-24T18:02", kind: "delivery", cost: "$0.42" },
      x: 0,
      y: 0,
    });
    const labels = Array.from(container.querySelectorAll(".timeline-details-card-label")).map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Type", "Cost"]);
    expect(container.querySelector(".timeline-details-card-title")?.textContent).toBe(
      "run-2026-09-24T18:02",
    );
  });

  it("shows the full set of fields when every one applies", () => {
    render({
      details: {
        id: "inc-1",
        what: "incident-7",
        kind: "incident",
        who: "agent:coder",
        duration: "4m12s",
        outcome: "resolved",
        cost: "$1.10",
      },
      x: 0,
      y: 0,
    });
    const labels = Array.from(container.querySelectorAll(".timeline-details-card-label")).map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Type", "Who", "Duration", "Outcome", "Cost"]);
  });
});
