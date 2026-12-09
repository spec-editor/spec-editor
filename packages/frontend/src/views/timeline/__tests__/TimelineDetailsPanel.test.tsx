// @vitest-environment jsdom
/**
 * @implements WID-041
 *
 * Component-level test for the pinned details panel: the close button/Esc
 * dismissal contract itself is exercised at the hook level in
 * `useTimelineElementDetails.test.tsx` (it owns the open/closed state); this
 * file mounts the real `TimelineDetailsPanel` to check what it actually
 * renders — the applicable-fields-only body, and the Deliver-inspector
 * links, including that a link wired with `onOpen` takes over the click
 * instead of letting the browser navigate.
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mcp = { callToolJson: async () => ({ models: [] }) };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcp }));
vi.mock("@/mcp/useSseEvents", () => ({ useSseEvents: () => undefined }));

import { TimelineDetailsPanel } from "../TimelineDetailsPanel";
import type { TimelineElementDetails } from "../timelineDetails";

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

function render(details: TimelineElementDetails, onClose: () => void) {
  act(() => {
    root.render(<TimelineDetailsPanel details={details} onClose={onClose} />);
  });
}

describe("TimelineDetailsPanel", () => {
  it("renders as a pinned panel, marked with its element id, no title attributes", () => {
    render({ id: "run-1", what: "run-2026-09-24T18:02", kind: "delivery" }, () => {});
    const panel = container.querySelector(".timeline-details-panel");
    expect(panel).not.toBeNull();
    expect(panel?.getAttribute("data-spec-id")).toBe("WID-041");
    expect(panel?.getAttribute("role")).toBe("complementary");
    expect(container.querySelectorAll("[title]")).toHaveLength(0);
    expect(container.querySelectorAll("title")).toHaveLength(0);
  });

  it("shows only the applicable fields, same rule as the hover card", () => {
    render(
      { id: "inc-1", what: "incident-7", kind: "incident", outcome: "resolved" },
      () => {},
    );
    const labels = Array.from(container.querySelectorAll(".timeline-details-panel-label")).map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Type", "Outcome"]);
  });

  it("calls onClose when the close button is clicked", () => {
    const onClose = vi.fn();
    render({ id: "run-1", what: "run-1" }, onClose);
    const button = container.querySelector<HTMLButtonElement>(".timeline-details-panel-close");
    expect(button).not.toBeNull();
    act(() => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("does not close on a plain mouseout of the panel — only the explicit close button/Esc do", () => {
    const onClose = vi.fn();
    render({ id: "run-1", what: "run-1" }, onClose);
    const panel = container.querySelector(".timeline-details-panel");
    act(() => {
      panel?.dispatchEvent(new MouseEvent("mouseout", { bubbles: true, relatedTarget: document.body }));
      panel?.dispatchEvent(new MouseEvent("mouseleave", { bubbles: false, relatedTarget: document.body }));
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(container.querySelector(".timeline-details-panel")).not.toBeNull();
  });

  it("renders links into the Deliver inspector and lets onOpen take over the click", () => {
    const onOpen = vi.fn();
    render(
      {
        id: "run-1",
        what: "run-2026-09-24T18:02",
        links: [{ label: "Open in Deliver: run-2026-09-24T18:02", href: "/deliver/runs/run-1", onOpen }],
      },
      () => {},
    );
    const link = container.querySelector<HTMLAnchorElement>(".timeline-details-panel-link");
    expect(link).not.toBeNull();
    expect(link?.textContent).toBe("Open in Deliver: run-2026-09-24T18:02");
    expect(link?.getAttribute("href")).toBe("/deliver/runs/run-1");

    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    act(() => {
      link?.dispatchEvent(event);
    });
    expect(onOpen).toHaveBeenCalledTimes(1);
    // onOpen took over navigation — the browser must not follow href.
    expect(event.defaultPrevented).toBe(true);
  });

  it("renders a plain href link when no onOpen is given (still points at the Deliver inspector)", () => {
    // Hash-only href: jsdom implements hash navigation but not a real page
    // load, so this exercises "no onOpen -> default anchor behavior" without
    // jsdom logging an unimplemented-navigation error for an unrelated path.
    render(
      {
        id: "run-1",
        what: "run-1",
        links: [{ label: "Open in Deliver", href: "#/deliver/runs/run-1" }],
      },
      () => {},
    );
    const link = container.querySelector<HTMLAnchorElement>(".timeline-details-panel-link");
    expect(link?.getAttribute("href")).toBe("#/deliver/runs/run-1");
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    act(() => {
      link?.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(false);
  });

  it("renders no links section when the element has none", () => {
    render({ id: "run-1", what: "run-1" }, () => {});
    expect(container.querySelector(".timeline-details-panel-links")).toBeNull();
  });

  it("moves focus to the close button when it mounts", () => {
    render({ id: "run-1", what: "run-1" }, () => {});
    const button = container.querySelector(".timeline-details-panel-close");
    expect(document.activeElement).toBe(button);
  });
});
