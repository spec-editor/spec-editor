// @vitest-environment jsdom
/**
 * @implements CON-011 — the read-only state a `?breakpoint=<id>` link to a
 * removed breakpoint opens: it says the breakpoint was removed, shows the
 * retained captured context, screenshot, dialogue transcript and occurrence
 * history, and offers no control whatsoever — no restore, no undo, nothing
 * that writes.
 */
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RemovedBreakpointPanel } from "../RemovedBreakpointPanel";
import { BREAKPOINT_REMOVED_HEADING, type RemovedBreakpointRecord } from "@/shell/breakpointRemovedState";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root | undefined;

function render(ui: ReactElement) {
  act(() => {
    root = createRoot(container);
    root.render(ui);
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  container.remove();
  root = undefined;
});

const RECORD: RemovedBreakpointRecord = {
  id: "BP-7",
  title: "Checkout total is wrong",
  capturedContext: [
    { label: "Screen", value: "SCR-013 Pipeline" },
    { label: "Element", value: "WID-019" },
    { label: "State", value: '{"cart":{"total":0}}' },
  ],
  screenshotUrl: "/blobs/bp-7.png",
  transcript: [
    { id: "t1", author: "owner", text: "The total ignores the discount." },
    { id: "t2", author: "model", text: "Which discount applies here?" },
  ],
  occurrences: [
    { id: "o1", at: "2026-09-20T10:00:00Z", note: "First capture" },
    { id: "o2", at: "2026-09-21T12:30:00Z" },
  ],
};

const q = (testid: string) => container.querySelector<HTMLElement>(`[data-testid="${testid}"]`);

describe("RemovedBreakpointPanel", () => {
  it("carries the control's spec id and says the breakpoint was removed", () => {
    render(<RemovedBreakpointPanel record={RECORD} />);

    expect(container.firstElementChild?.getAttribute("data-spec-id")).toBe("CON-011");
    expect(q("bp-removed-BP-7")).not.toBeNull();
    expect(q("bp-removed-banner")?.getAttribute("role")).toBe("status");
    expect(container.textContent).toContain(BREAKPOINT_REMOVED_HEADING);
    expect(container.textContent).toContain("read-only");
    expect(container.textContent).toContain("cannot be undone");
  });

  it("shows the retained context, transcript and occurrence history", () => {
    render(<RemovedBreakpointPanel record={RECORD} />);

    const context = q("bp-removed-context");
    expect(context?.textContent).toContain("SCR-013 Pipeline");
    expect(context?.textContent).toContain("WID-019");
    expect(context?.textContent).toContain('{"cart":{"total":0}}');
    expect(q("bp-removed-screenshot")?.getAttribute("src")).toBe("/blobs/bp-7.png");

    const transcript = q("bp-removed-transcript");
    expect(transcript?.textContent).toContain("The total ignores the discount.");
    expect(transcript?.textContent).toContain("Which discount applies here?");

    const occurrences = q("bp-removed-occurrences");
    expect(occurrences?.querySelectorAll("li")).toHaveLength(2);
    expect(occurrences?.textContent).toContain("2026-09-20T10:00:00Z");
    expect(occurrences?.textContent).toContain("First capture");
  });

  it("offers no control at all — no restore, no undo, nothing that writes", () => {
    render(<RemovedBreakpointPanel record={RECORD} />);

    expect(container.querySelectorAll("button, input, textarea, select, a[href]")).toHaveLength(0);
    expect(container.querySelectorAll('[role="button"], [onclick]')).toHaveLength(0);
    // Not even the word: the panel never suggests a way back onto the board.
    expect(container.textContent).not.toMatch(/restore/i);
  });

  it("renders a capture that kept less without falling over", () => {
    render(
      <RemovedBreakpointPanel
        record={{ id: "BP-8", title: "No context", capturedContext: [], transcript: [], occurrences: [] }}
      />,
    );

    expect(container.textContent).toContain(BREAKPOINT_REMOVED_HEADING);
    expect(q("bp-removed-screenshot")).toBeNull();
    expect(container.textContent).toContain("No context was captured.");
    expect(container.textContent).toContain("The dialogue was never started.");
    expect(container.textContent).toContain("No occurrences were recorded.");
  });
});
